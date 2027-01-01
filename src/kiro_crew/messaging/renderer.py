"""Layer 2 -- abstract output events + the ``Renderer`` contract.

The ``TurnDriver`` consumes provider events and emits the channel-neutral
``OutputEvent`` stream defined here. Each transport supplies a ``Renderer``
that maps those abstract events onto its native surface.

``prompt_choice`` is a FIRST-CLASS event (not generic "permission text"):
each Renderer maps it to its native interactive widget. ``[OPTIONS: a | b]``
trailers are the TEXT path: each widget-capable renderer re-parses the
trailer from its own accumulated text and MUST route the parsed list through
:func:`apply_options_cap` before building widgets, so at most
``capabilities.max_buttons`` choices render interactively and the remainder
degrades to a numbered text list the user can answer by typing. The cap is
ENFORCED (see ``test/test_capability_ledger.py``) and pinned per channel by
the cross-channel contract test in ``test/test_options_cap_contract.py`` —
a widget-capable renderer that skips the helper fails that test.
Channels declaring ``max_buttons=0`` render no widget and route the whole
trailer through :func:`render_options_as_text`, which numbers every choice
through the same :func:`format_overflow` sink: each becomes a numbered line the
user answers by typing, rather than being deleted along with the trailer. The
proactive sends (``dashboard/messaging_api/channel_delivery.py``) and the
cross-surface reply mirror call it on EVERY channel, because
``transport.send_message`` takes no choices and so builds no widget. Four channels deliver the
numbered list -- Weixin, iMessage and Feishu through this function, WeCom through
its own streaming-aware copy (see below) -- and
``test/test_options_cap_contract.py`` drives each one. WhatsApp declares ``max_buttons=0`` and does NOT: its renderer strips a
complete trailer (``whatsapp/turn_renderer.py::_strip_options``) and the choices
are lost, which is a gap rather than a position -- so a ``0`` here is not on its
own a promise that the list survives.

Webex is the widget channel that ALSO always ships the numbered text: it declares
Adaptive Card actions, but the inbound half of a press rides an undocumented
websocket, so the typed form has to stay answerable on its own. It reaches
:func:`apply_options_cap` directly — the widget-channel path, which returns the
kept choices for the card as well as the body — rather than
:func:`render_options_as_text`, which keeps only the body.
"""

from __future__ import annotations

import hashlib
import secrets
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import redaction_seams
from kiro_crew.constants import (
    MARKER_CLOSERS,
    OPTIONS_RE_TRAILER,
    _leading_wrapper_start,
    relocate_glued_tail_marker,
    strip_control_comments,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.tables import render_tables, render_tables_with_metadata
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.option_marker_scan import crosses_line, option_labels
from kiro_crew.security import (
    CREDENTIAL_REDACTION_TAGS,
    redact_credentials,
    redact_exfiltration_urls,
)

# Abstract output event kinds.
TEXT_CHUNK = "text_chunk"
THINKING = "thinking"
TOOL_CALL = "tool_call"
TOOL_RESULT = "tool_result"  # a tool call reached a terminal outcome (see tool_status)
TOOL_TITLE = "tool_title"  # a call already announced has its real title now
PROMPT_CHOICE = "prompt_choice"
COMPACTION = "compaction"
DONE = "done"
STEER_CONSUMED = "steer_consumed"  # kiro-cli folded a mid-turn steer at a boundary
REFUSAL_HOP = "refusal_hop"  # a refusal hop cut the refused model's text (``text``)
REFUSAL_KEPT = "refusal_kept"  # nothing answered the hop: its cut text is the reply's

OUTPUT_KINDS = frozenset(
    {
        TEXT_CHUNK,
        THINKING,
        TOOL_CALL,
        TOOL_RESULT,
        TOOL_TITLE,
        PROMPT_CHOICE,
        COMPACTION,
        DONE,
        STEER_CONSUMED,
        REFUSAL_HOP,
        REFUSAL_KEPT,
    }
)


@dataclass
class OutputEvent:
    """A channel-neutral output event emitted by the TurnDriver."""

    kind: str
    text: str = ""  # text_chunk / thinking
    tool_call_id: str = ""  # tool_call
    # ``title``/``tool_purpose`` describe a tool on BOTH kinds that carry one:
    # tool_call announces it, prompt_choice asks permission for it. Carrying them
    # on the prompt is what lets a renderer name the tool the request is actually
    # about instead of the last one it happened to see.
    # tool_call / tool_title / prompt_choice (display title: derived, or "Running: X")
    title: str = ""
    # tool_call: the tool's PROGRAMMATIC identity (`_meta.kiro.toolName`), kept
    # apart from ``title`` because the title is display copy — derived from the
    # arguments, localisable, and free to change — while a renderer's behaviour
    # rules (the Slack `wait` stream rollover) must key on what the tool IS.
    # Empty when the transport sent no identity; renderers then fall back to the
    # title, which is what they matched on before the identity travelled.
    # prompt_choice: the same identity of the tool asked about, set only from a
    # pair :func:`trusted_mcp_identity` accepts, beside ``mcp_server``.
    tool_name: str = ""
    # prompt_choice: the MCP server the call is routed to (``_meta.kiro.mcpServerName``),
    # so an approver can see WHERE a tool runs: ``email_send`` alone does not say which
    # mail server sends it. "" for a built-in, a shell call or an unproven identity.
    mcp_server: str = ""
    tool_kind: str = ""  # tool_call (e.g. "read"/"execute" — drives phase emoji)
    tool_purpose: str = ""  # tool_call / prompt_choice (human-readable purpose)
    # tool_result: the call's TERMINAL outcome as the ACP layer reported it, one
    # of ``acp.types.TERMINAL_TOOL_STATUSES`` ("completed" / "failed" /
    # "cancelled" / "canceled" / "refused"). A renderer reads it to finalize that
    # call's card honestly instead of marking every call complete; anything other
    # than "completed" is a call that did NOT succeed. Empty on every other kind.
    tool_status: str = ""
    options: list[dict[str, Any]] = field(default_factory=list)  # prompt_choice
    request_id: str | int = ""  # prompt_choice correlation
    # prompt_choice: the tool's own arguments, redacted, so a renderer can show
    # WHAT is being approved rather than only its name. "" when the provider
    # supplied none, which a renderer must treat as "no detail available" —
    # never as "no arguments".
    tool_input: str = ""
    context_usage_pct: float = 0.0  # compaction
    stop_reason: str = ""  # done
    # done: the driver's empty-turn verdict (``driver.empty_turn_notice``) --
    # the sentence to post in place of a bare placeholder when the turn closed
    # with no assistant text, ``""`` when it produced text or was cancelled.
    # prompt_choice: the high-risk line of a held irreversible cloud command
    # (``person_ask.soft_card_line``), host-written; ``""`` for any other prompt.
    notice: str = ""
    # prompt_choice: a reason the person types with a Deny reaches the model for
    # this request (``AcpEvent.takes_rejection_reason``), so a renderer may offer a
    # way to type one. False on every other kind.
    takes_reason: bool = False
    # text_chunk: this text ENDS the text that came before the last tool call.
    # The driver's stream redactor holds a trailing run until it can see what
    # follows, so the last word before a call ("...writes the local overlay.")
    # is released only with the first text after it. The driver splits that
    # held run off into its own chunk with this flag, so a renderer that keeps
    # each tool step's text apart can put it back where it was written. May be
    # empty: the held run could not be told apart (a redaction reached across
    # the join), and the earlier text simply ends where it already ended.
    continues_segment: bool = False
    # tool_call: the text before this call is not complete yet -- its last run
    # is still held and arrives later as a ``continues_segment`` chunk.
    text_held: bool = False
    # tool_call / tool_title: the whole (redacted) command when ``title`` is its
    # raw fallback cut to one line, ``""`` when ``title`` is a derived action.
    raw_title: str = ""
    # text_chunk: this text is only the adapter's control notices (claude's
    # "Compacting..."), not the model's answer. Renderers show it as usual;
    # the compaction replay guard does not count it as output.
    control_notice: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "tool_call_id": self.tool_call_id,
            "title": self.title,
            "tool_kind": self.tool_kind,
            "tool_purpose": self.tool_purpose,
            "tool_status": self.tool_status,
            "options": [dict(o) for o in self.options],
            "tool_input": self.tool_input,
            "request_id": self.request_id,
            "context_usage_pct": self.context_usage_pct,
            "stop_reason": self.stop_reason,
            "notice": self.notice,
            "continues_segment": self.continues_segment,
            "text_held": self.text_held,
            "raw_title": self.raw_title,
        }


def chunk_text(text: str, max_chars: int) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars`` characters.

    Pure helper used by Renderers to honor ``capabilities.max_message_chars``.
    Returns ``[]`` for empty input. A non-positive ``max_chars`` disables
    chunking (returns the text as a single chunk).
    """
    if not text:
        return []
    if max_chars <= 0 or len(text) <= max_chars:
        return [text]
    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


@redaction_seams.in_seam(redaction_seams.CHANNELS)
def chunk_for_transport(
    text: str,
    capabilities: TransportCapabilities,
    *,
    redactor: Callable[[str], str] | None = None,
) -> list[str]:
    """Split *text* into parts the transport will accept, in ITS unit.

    Prefers ``max_message_bytes`` when the platform declares one, because a
    character count cannot express a byte cap without being wrong in one
    direction or the other: the only safe char value is the byte budget over four
    (the worst case for a 4-byte code point), which cuts an ASCII reply into
    quarters, while the true char cap would let a CJK reply exceed the byte limit
    and be truncated on send.

    BOTH paths are fence-aware: the byte path via
    :func:`~kiro_crew.messaging.split.split_markdown_bytes`, the char path via
    :func:`~kiro_crew.messaging.split.split_markdown_safe`. A blind fixed-width
    slice through a code block leaves the second chunk with no opener, so every
    line in it renders as prose and a channel's markdown-dialect converter
    rewrites the ``**``/``#``/``- `` INSIDE the code -- and a sub-agent diff or
    cron log dump is exactly that shape. Callers that want a raw fixed-width cut
    reach for :func:`chunk_text` directly.

    ``redactor`` is the credential grader threaded into the seam checks on both
    paths. It defaults to ``_default_redactor``, but a COMPOSED host (a session
    carrying companion-contributed credential patterns) must pass its own
    ``redact_via_context``: the default pair does not know the companion patterns,
    so a companion-only credential split across a seam would be graded by the
    narrower pair and delivered whole across two adjacent messages. The Slack and
    dashboard sinks already redact their DISPLAY text with ``redact_via_context``;
    passing the same grader here keeps the seam check as wide as the display pass.
    """
    # Local imports: split.py is a heavier pure-Python module and only these
    # paths need it, so the renderer contract stays cheap to import.
    #
    # ``redactor`` defaults to ``_default_redactor`` (resolved here, not as a def
    # default, because that helper is defined below this function).
    if redactor is None:
        redactor = _default_redactor
    # ``getattr`` with the field's own ``0`` default, not attribute access: the
    # real ``TransportCapabilities`` always carries ``max_message_bytes``, but a
    # capabilities-shaped object from before the field existed must degrade to the
    # char path (``0`` = "no byte cap") rather than raising -- the same honest
    # default the dataclass declares.
    max_bytes = getattr(capabilities, "max_message_bytes", 0)
    if max_bytes > 0:
        from kiro_crew.messaging.split import (
            _made_collapse_clean,
            bounded_for_delivery,
            chunk_utf8_bytes,
            repaired_for_delivery,
            split_markdown_bytes,
        )

        # Graded after the split rather than during it: every caller of this helper
        # sends each unit as its own message, so a boundary here is a seam between
        # two messages a reader reads in order, and a key written across a line
        # break is invisible to a per-message scan yet whole on screen once the
        # break is gone. The byte splitter takes no redactor -- it reaches its
        # budget by shrinking a CHARACTER limit and retrying, which a cut that may
        # decline to cut would not terminate on -- so the guarantee is established
        # on the sequence it produced. ``bounded_for_delivery`` grades only the
        # slices IT cuts inside a chunk, never the splitter's own inter-chunk seams,
        # so those seams are graded here with ``repaired_for_delivery``.
        #
        # The repaired body is RE-SPLIT and RE-GRADED, not trusted after one pass:
        # ``repaired_for_delivery`` can answer with the source UNCHANGED (no literal
        # span collapses to a key and the whole-text canonical collapse reads clean),
        # and a position-dependent rule like the ``^``-anchored heading marker can
        # still rejoin a key once a byte cut makes a ``#`` piece-leading -- so a
        # single re-split can reproduce the exact unsafe sequence.
        # Shrink the byte budget and re-split until the delivered sequence rejoins
        # no key (``repaired_for_delivery`` returns ``None``). The budget is halved
        # all the way to the 1-byte floor -- a small ``max`` tries would stop far
        # above it (eight halvings of a 7 KiB cap lands at ~58, not 1), returning a
        # still-unsafe sequence. If even the floor cannot separate the halves (a
        # run wider than one byte between them), fall back to the splitter's own
        # fail-closed answer, ``_made_collapse_clean``, which gives up the rejoining
        # whitespace rather than the key. The final ``bounded_for_delivery`` then
        # caps each chunk with the byte cutter.
        body = text
        budget = max_bytes

        def _cut_bytes(repaired: str) -> list[str]:
            # The rule the byte path will cut a repair by, threaded into the grade
            # so the repair is judged by the same reading that refused the pieces.
            return split_markdown_bytes(repaired, budget)

        pieces = split_markdown_bytes(body, budget)
        while True:
            repaired = repaired_for_delivery(body, pieces, redactor, _cut_bytes)
            if repaired is None:
                break  # the current sequence rejoins no key -- deliver it.
            # ``repaired`` is a collapse fixed point; re-split and re-grade it at the
            # same budget first.
            body = repaired
            pieces = split_markdown_bytes(body, budget)
            if repaired_for_delivery(body, pieces, redactor, _cut_bytes) is None:
                break
            if budget <= 1:
                # The 1-byte floor still rejoins (a run wider than one byte between
                # the halves): give up the whitespace, not the key. ``_made_collapse
                # _clean`` returns a body safe to cut at any budget.
                body = _made_collapse_clean(body, redactor)
                pieces = split_markdown_bytes(body, max_bytes)
                break
            budget = max(1, budget // 2)
            pieces = split_markdown_bytes(body, budget)
        return bounded_for_delivery(pieces, max_bytes, redactor, chunk_utf8_bytes)
    from kiro_crew.messaging.split import bounded_for_delivery, split_markdown_safe

    units = split_markdown_safe(text, capabilities.max_message_chars, redactor=redactor)
    # Bounded for the same reason every capped caller does it: the credential-aware
    # cut is fail-closed and can answer with the text whole, and a transport that
    # caps by slicing would drop that answer's tail after every scan has run. Pass
    # ``chunk_text`` as the LAST-RESORT cutter rather than defaulting to
    # ``split_markdown_safe``: that default is documented to return a chunk OVER the
    # budget by its fence scaffolding (a long opener/info string), which every caller
    # then delivers as one message and the transport truncates with no signal.
    # ``chunk_text`` is the hard character cut that guarantees the budget, and the
    # grade covers the boundaries it creates.
    return bounded_for_delivery(units, capabilities.max_message_chars, redactor, chunk_text)


def cap_choices(
    choices: list[str], capabilities: TransportCapabilities
) -> tuple[list[str], list[str]]:
    """Split a parsed ``[OPTIONS:]`` list at ``capabilities.max_buttons``.

    Returns ``(kept, overflow)``. ``max_buttons <= 0`` keeps nothing and
    overflows everything, which is what makes a zero-widget channel the
    all-overflow case rather than a special case. Pure — callers that must
    transform choices before display (Slack redacts at the sink) split here and
    format overflow themselves via :func:`format_overflow`.
    """
    n = capabilities.max_buttons
    if n <= 0:
        return [], choices
    return choices[:n], choices[n:]


def display_safe_for(
    text: str,
    capabilities: TransportCapabilities,
    *,
    redactor: Callable[[str], str] | None = None,
) -> str:
    """:func:`display_safe`, with the mention defang applied only where it belongs.

    The channel-NEUTRAL proactive sinks (the dashboard's channel-addressed send and
    the owner-DM leg) render untrusted text into a message body on whichever
    transport they were handed, so they need the display-form credential redaction
    unconditionally -- and the broadcast-mention defang only on a platform that
    actually parses one.

    Webex is why this is a capability rather than a constant: it has no broadcast
    grammar AND its allow-list IS email addresses, so defanging inserts a
    zero-width space after every ``@`` and every address the agent prints becomes
    uncopyable. Its own renderer already avoids that (``webex_display_safe``); the
    neutral sinks read the declaration instead of importing a channel symbol,
    which is what keeps them neutral.

    Control-tag comments are stripped first, same as :func:`display_safe` —
    the deterministic backstop against a dashboard-authored control tag
    reaching channel users as literal text.

    ``redactor`` defaults to ``_default_redactor``. A caller in a composed host
    passes ``redact_via_context`` so companion credential patterns apply too, the
    same reason :func:`chunk_for_transport` takes one.
    """
    text = strip_control_comments(text or "")
    safe, _ = redact_for_display(text, redactor or _default_redactor)
    if not capabilities.mention_grammars:
        return safe
    return safe.replace("@", "@\u200b").replace("<!", "<\u200b!")


def session_provenance_tag(session_key: str) -> str:
    """A short, stable, non-reversible tag for the session that posted a widget.

    Option buttons can outlive the conversation that rendered them. The tag lets
    a dispatcher compare the posting session with the conversation's current
    target before model-authored choice text enters a turn. A digest keeps the
    internal key out of client-visible callback data; it is deterministic so the
    check survives a gateway restart. This is an equality gate, not an authority
    token: forging it grants no capability beyond typing the same text.
    """
    if not session_key:
        return ""
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:12]


def trusted_mcp_identity(event: object) -> tuple[str, str]:
    """``(server, tool)`` of the MCP tool a permission *event* asks about, or ``("", "")``.

    Read from the ``_meta.kiro`` identity the ACP layer marked ``mcp_identity_trusted``,
    never from the title the model wrote, and only when it names a server: a built-in
    or a shell call has no server, and an unproven pair names nothing an approver can
    rely on. Each field is type-checked, so an event shape that lacks them (a shim, a
    stand-in) reads as unproven rather than as an attribute that merely exists.
    """
    if getattr(event, "mcp_identity_trusted", False) is not True:
        return "", ""
    server, tool = getattr(event, "mcp_server_name", ""), getattr(event, "tool_name", "")
    if not isinstance(server, str) or not server.strip():
        return "", ""
    return server, tool if isinstance(tool, str) else ""


#: Bound on each name an approval prompt's MCP identity line shows, taken BEFORE the
#: channel's escaping: a kept name runs to 512 characters and escaping can grow it
#: fourfold, so two unbounded names could pass the 3000 characters Slack allows one
#: text.
MCP_IDENTITY_NAME_MAX = 200


def mcp_identity_line(server: str, tool: str, fmt: Callable[[str], str] = str) -> str:
    """The line naming the MCP server and tool an approval prompt asks about, or ``""``.

    *server* and *tool* are :attr:`Renderer.prompt_mcp_identity`, the trusted
    ``_meta.kiro`` pair, not the title: ``email_send`` on a prompt does not say which
    server sends the mail, and the model chooses the title. ``""`` when no server is
    named, so a built-in or unproven call's prompt is unchanged. Each name is
    stripped, scrubbed like every other string a prompt posts, and cut to
    :data:`MCP_IDENTITY_NAME_MAX`; only THEN does *fmt* apply the channel's own
    escaping and styling, so the cut can never split an escape. A blank tool reads
    ``unnamed tool``. The Slack, Teams, Webex, WhatsApp and Telegram prompts draw
    their identity line here.
    """
    if not server.strip():
        return ""
    shown: list[str] = []
    for name in (server.strip(), tool.strip() or "unnamed tool"):
        name, _ = redact_exfiltration_urls(name)
        name, _ = redact_credentials(name)
        shown.append(fmt(name[:MCP_IDENTITY_NAME_MAX]))
    return f"MCP tool: {shown[0]} / {shown[1]}"


def new_approval_nonce() -> str:
    """A per-prompt token that makes a STALE widget's press unusable.

    Shared because the hazard is: ACP request ids restart at 1 in every provider
    process, so an approve/deny control still sitting in a chat from a previous run
    names a request id that is live again for a DIFFERENT tool. Every channel with a
    clickable approval has to mint one, compare it on resolve, and retire it with the
    prompt -- and three independent copies of that is how one of them ends up with a
    weaker token or none at all. The session picker (``PickerRegistry.mint``) mints
    from here too: a press on a stale list of sessions is the same hazard wearing a
    different label, so it is not a reason for a second generator.

    ``token_urlsafe(8)`` is ~11 chars of 64 bits, which fits inside Telegram's
    64-BYTE ``callback_data`` cap alongside the request id and the decision.
    """
    return secrets.token_urlsafe(8)


def nonce_eq(minted: str, candidate: str) -> bool:
    """Whether *candidate* is the *minted* nonce — total over every ``str``.

    The press side of the mint: every channel resolves its widget press through
    this one compare, just as every channel mints through
    :func:`new_approval_nonce`. ``secrets.compare_digest`` raises ``TypeError``
    when either side is a ``str`` holding a non-ASCII character, and *candidate*
    arrives from a press payload the platform echoes back — so a bare str/str
    compare turns the fail-closed refusal the callers document into an exception
    that escapes before the caller's audit line runs.

    Both sides go through the injective UTF-8 ``surrogatepass`` mapping instead,
    which every plaintext platform payload survives (UTF-8 round-trips it) and a
    lone surrogate that ``json.loads`` accepted survives as well: equal strings
    keep matching, unequal strings keep refusing, and a malformed press answers
    False — the same mismatch an ordinary wrong nonce gets — rather than raising.
    Empty sides deny: an unarmed nonce must never match a press that carries none.
    """
    if not minted or not candidate:
        return False
    return secrets.compare_digest(
        minted.encode("utf-8", "surrogatepass"),
        candidate.encode("utf-8", "surrogatepass"),
    )


def _default_redactor(text: str) -> str:
    """The same pair ``TurnDriver`` streams provider text through.

    Module scope on purpose: ``security`` is a pure-regex module with no vendor
    dependencies -- the same module ``messaging.driver`` imports directly for its
    own stream redaction -- so this adds no import-time cost and nothing that
    could touch an event loop.

    Text the credential plan leaves as written is returned after that one plan:
    the URL pass replaces only values the same plan reads inside a URL, so on such
    text it is a no-op and the pair returns the text unchanged. Every display
    reading of a clean message is such text, so a message costs one plan per
    reading rather than two. Any other text goes through the pair.
    """
    text = text or ""
    if redact_credentials(text)[0] == text:
        return text
    out, _ = redact_exfiltration_urls(text)
    out, _ = redact_credentials(out)
    return out


@redaction_seams.in_seam(redaction_seams.CHANNELS)
def display_safe(text: str) -> str:
    """Redact *text* against what the platform will SHOW, then defang mentions.

    The shared outbound display sink: every surface that renders untrusted text
    into a channel message goes through here, so one text cannot be sanitized two
    ways. Used by this module's overflow list and by the dashboard's channel
    notices.

    Order matters. Redaction runs FIRST, on the canonical display form, because
    the ZWSP insertion below is itself a transformation applied after the scan
    -- exactly the class of reassembly hazard the display redactor exists to
    close, and inserting the ZWSP first could split a key so the regex stops
    matching it while the platform still renders it whole.

    The defang covers both mention grammars because the callers are
    channel-neutral: ``@`` for Discord/Telegram users and ``@everyone``, ``<!``
    for Slack's ``<!channel>``.

    Control-tag comments are stripped first (fence/inline-code aware): channel
    formatters render HTML comments literally, so a dashboard-authored
    ``<!-- keep-visible -->`` or ``deliver:``/``plan_task_id:`` tag
    delivered to a channel would otherwise reach end users as visible text.
    The prompt rule only contains the emitter; this is the deterministic
    backstop on the message itself.
    """
    text = strip_control_comments(text or "")
    safe, _ = redact_for_display(text, _default_redactor)
    return safe.replace("@", "@\u200b").replace("<!", "<\u200b!")


#: The host-written label that opens the echo of a message a person typed in
#: the dashboard, on Slack (bold) and every other linked channel (plain). It
#: says where the message came from, so a remote reader does not take it for
#: the agent's own output next to the "Thinking…" placeholder.
MIRROR_ECHO_LABEL = "Sent from Kiro Crew:"


def credential_redaction_notice(count: int) -> str:
    """The notice a channel sends after delivering text redaction rewrote.

    Lives beside :func:`display_safe` because it is the other half of the same
    outbound contract: that function guarantees the credential does not reach the
    channel, and this one tells the reader it happened. Shared across channels so
    one sentence cannot drift into per-channel spellings that each have to be
    reviewed for leaked bytes.

    ``count`` is the number of redaction placeholders standing in the text that
    actually shipped, so the wording matches what the reader can see above the
    notice. It carries NO secret bytes: by the time it is built a tag has already
    replaced them, and only the count is used.

    Says "a redaction placeholder" rather than naming a specific tag, because the
    redactor emits more than one (``security.CREDENTIAL_REDACTION_TAGS``) and
    naming one would print a marker the reader cannot find whenever the
    substitution came from a different pass.

    Plain text with no markup and no emoji, so one string is correct on every
    channel: Slack renders mrkdwn, iMessage renders nothing. "The message above"
    holds for both, because every caller sends this as its own message BELOW the
    answer rather than appending to it.

    The second sentence is deliberately blunt: a redacted command is not a working
    command. Saying only "a credential was removed" still leaves the reader
    pasting text that cannot run, which is the reported failure -- an opaque
    downstream error far from the real cause.
    """
    subject = "A credential" if count == 1 else f"{count} credentials"
    verb = "was" if count == 1 else "were"
    return (
        f"Security notice: {subject} in the message above {verb} replaced with a "
        "redaction placeholder. Any command shown will not work if you paste it "
        "as-is; supply the secret yourself on the machine where you run it."
    )


def redaction_notice(cred_count: int, url_count: int = 0) -> str:
    """The notice a channel sends after delivering text the redactors rewrote.

    Every channel delivery surface runs ``security.redact_exfiltration_urls`` then
    ``security.redact_credentials`` over the text it ships. Both mask credential
    VALUES only (inside a URL or not) and neither replaces a URL whole, so every
    placeholder a reader sees is a credential tag. ``cred_count`` is the number of
    ``CREDENTIAL_REDACTION_TAGS`` placeholders in the delivered text, and the
    sentence is :func:`credential_redaction_notice`'s.

    ``url_count`` is the second count :func:`count_redaction_tags` returns, which
    is always 0; it stays in the signature for the surfaces that pass both counts
    through, and a non-zero one is a caller bug.

    Same delivery contract as the credential notice: plain text, no markup, no
    emoji, one string for every channel, sent as its own message BELOW the
    answer. The credential count must be non-zero -- the caller gates on that,
    and a zero call is a caller bug rather than a silent empty message.
    """
    if cred_count < 1 or url_count:
        raise ValueError("redaction_notice needs at least one credential placeholder to describe")
    return credential_redaction_notice(cred_count)


def count_redaction_tags(text: str) -> tuple[int, int]:
    """Count the redaction placeholders in delivered text.

    Returns ``(cred_count, url_count)`` -- the two arguments
    :func:`redaction_notice` takes, in its order. A credential tag is a CLOSED
    set of constant strings (``CREDENTIAL_REDACTION_TAGS``), matched exactly and
    summed so an encoded-credential-only answer is not missed. ``url_count`` is
    always 0: no redactor replaces a URL whole, and a credential inside a URL is
    counted as a credential.

    Count from the DELIVERED text rather than a redactor's warnings list:
    chunked surfaces redact on the way out, so re-redacting the assembled answer
    reports nothing while the placeholders are plainly visible in what shipped.
    """
    return sum(text.count(tag) for tag in CREDENTIAL_REDACTION_TAGS), 0


def repaired_after_a_sent_tail(
    sent_tail: str, remainder: str, redactor: Callable[[str], str]
) -> str | None:
    """*remainder* with the span that completes a key after *sent_tail* given up.

    ``None`` when the pair is clean, which is the common answer.

    A streaming channel seals a chunk whose tail is a credential PREFIX. That
    prefix matches nothing, so every scan passes it and the message is sent; the
    characters completing the key arrive afterwards, and the reader scrolling the
    two messages reads the key whole while neither message holds it. The sent
    message cannot be recalled, so the side still open to repair is the one not yet
    delivered, and giving up the span that completes the key is what closes the
    seam: the delivered message keeps a fragment, which is not a credential.

    Only that leading span is given up. Everything after it is the reply as written,
    sliced rather than reassembled, so no break and no markup is lost anywhere else
    in the message.
    """
    from kiro_crew.messaging.split import offset_clear_of_a_sent_tail

    offset = offset_clear_of_a_sent_tail(sent_tail, remainder, redactor)
    if not offset:
        return None
    return CREDENTIAL_REDACTION_TAGS[0] + remainder[offset:]


def _choice_display_safe(text: str, capabilities: TransportCapabilities | None) -> str:
    """The choice-label display sink, target-aware when the target is known.

    ``None`` means "no declaration to consult", which defangs unconditionally --
    the conservative direction, because a needless defang mangles text cosmetically
    while a missing one lets a prompt-injected ``@everyone`` mass-notify.
    """
    if capabilities is None:
        return display_safe(text)
    return display_safe_for(text, capabilities)


def format_overflow(
    overflow: list[str], start: int, capabilities: TransportCapabilities | None = None
) -> str:
    """Number overflow choices continuing after ``start`` widget slots.

    Widget + text form ONE list: ``start=3`` yields ``4. …``. The user
    answers an overflow choice by typing it — a typed reply is a plain
    message on every channel, so no reply-parser is required.

    Two sanitisations happen at this sink, both because overflow lands in the
    message BODY while the widget path put the same text in a plain-text
    label:

    * **credentials, in DISPLAY form.** The body is markdown-parsed, so a key
      split by a code span or emphasis (``AKIA`` + backtick + rest) is whole on
      screen while the driver's byte-level stream redactor saw it broken.
      Slack's widget path already routes choices through the display redactor
      for this reason; overflow must not be the hole that reopens it on
      Telegram and Discord, which have no display-state pass of their own.
      Enforcing it HERE rather than per renderer is the same argument that put
      the cap in shared code: a channel cannot forget what it does not call.
    * **mention syntax.** Widget labels render as plain text, but the body is
      where the platforms parse mentions — a prompt-injected ``@everyone`` /
      ``<!channel>`` choice would otherwise mass-notify. ZWSP insertion
      matches the precedent in ``discord/session_resume.py``: ``@\\u200b``
      breaks discord/telegram @-mentions and slack ``<@U…>``; ``<\\u200b!``
      breaks slack broadcast ranges (``<!channel>``, ``<!here>``,
      ``<!everyone>``).

    *capabilities* makes the mention half target-aware. Omitting it defangs
    unconditionally, which is the safe direction and what the three callers that
    render onto one known channel already rely on; a caller holding the target's
    declaration passes it so a platform with no broadcast grammar is not defanged
    into unusable text (see :func:`display_safe_for`). The credential half is
    unconditional either way -- no capability turns it off.
    """
    return "\n".join(
        f"{start + i + 1}. {_choice_display_safe(c, capabilities)}" for i, c in enumerate(overflow)
    )


def apply_options_cap(
    body: str, choices: list[str], capabilities: TransportCapabilities
) -> tuple[str, list[str]]:
    """Enforce ``capabilities.max_buttons`` on a parsed ``[OPTIONS:]`` list.

    The ``max_buttons`` analogue of :func:`chunk_text`. Widget-capable
    renderers call this between parsing the trailer and building the native
    widget, so the cap lives in shared code and the per-channel contract
    test can pin it.

    Returns ``(body, kept_choices)``: the first ``max_buttons`` choices are kept
    for the widget and the remainder is appended to ``body`` as a numbered text
    list, numbering continued after the widget slots, rather than dropped — so
    the user still learns those choices exist. A list that fits leaves ``body``
    byte-identical; the kept choices are still redacted (see below).

    ``max_buttons <= 0`` needs no branch of its own: :func:`cap_choices` keeps
    nothing and overflows everything, so a button-less channel is the
    all-overflow case and every choice becomes a numbered line through the same
    sanitising sink. Dropping the list there would delete the answers to a
    question the agent just asked and leave the user no way to see what was
    offered.

    **The KEPT choices are redacted, not just the overflow.** A choice label is
    LLM-authored text rendered into a channel, exactly like the overflow list, so
    redacting only the overflow half would leave a markup-split credential intact
    on the button -- and again in the press echo, which quotes the label back. On a
    forum Topic that is every allow-listed participant. Slack redacts at this same
    point (``slack/format.py``'s ``_redact_choices``); doing it here covers every
    widget channel at once rather than per renderer, so a channel added later
    cannot miss it.

    Both halves go through :func:`display_safe_for` rather than :func:`display_safe`,
    so the mention defang honours ``capabilities.mention_grammars`` -- which this
    function already holds. Redaction is unconditional; only the defang is target
    aware. Webex is the case that makes the difference visible: it parses no
    broadcast grammar and its allow-list IS email addresses, so defanging its
    Adaptive Card labels and numbered fallback would render every address the agent
    offers uncopyable, which is the cost the capability exists to avoid.
    """
    kept, overflow = cap_choices(choices, capabilities)
    kept = [display_safe_for(c, capabilities) for c in kept]
    if not overflow:
        return body, kept
    lines = format_overflow(overflow, start=len(kept), capabilities=capabilities)
    return _append_block(body, lines), kept


def _append_block(body: str, lines: str) -> str:
    """*lines* after *body* with one blank line between, or *lines* alone."""
    if not body:
        sep = ""
    elif body.endswith("\n"):
        sep = "\n"
    else:
        sep = "\n\n"
    return f"{body}{sep}{lines}"


def split_options_trailer(text: str, *, hide_partial: bool = False) -> tuple[str, list[str]]:
    """Split a trailing ``[OPTIONS:]`` marker off *text* into ``(body, choices)``.

    The ONE parse of that marker. Widget-capable renderers need both halves and
    :func:`render_options_as_text` returns only the body, so both reach the marker
    through here rather than every caller repeating the same steps: search the
    shared trailer regex, ``rstrip`` the body, split the group on ``|``, drop the
    blanks, and decide what to do with an unfinished marker. A parse duplicated per
    channel is a parse that drifts per channel, silently, because each copy looks
    right in isolation.

    Only a COMPLETE, end-anchored marker yields choices, and both halves of that
    matter:

    * A quoted ``[OPTIONS:`` mid-answer cannot swallow the body between it and
      some later ``]`` -- the end-of-buffer anchor is what prevents that.
    * An unfinished ``[OPTIONS`` tail is not a marker yet, so what to do with it
      is the CALLER's question, which is why it is a parameter rather than a
      policy baked in here.

    *hide_partial* is that question, and the channels genuinely answer it
    differently:

    * ``True`` -- a STREAMING surface's live frames (Discord, Telegram, WeCom and Webex's
      status frame). The text is still arriving, so a partial marker really may be
      a marker mid-flight, and showing reserved protocol as raw text is the cost
      being avoided. Safe there precisely because the frame is transient: the next
      frame, or the sealed answer, re-renders from the full buffer. Held back is
      only a tail that can still BECOME the trailer -- ``[OPTIONS`` as the final
      bytes, or ``[OPTIONS:`` with its content still open. A tail where any other
      byte follows ``[OPTIONS`` is grammar-dead (the trailer opens ``[OPTIONS:``),
      so it is quoted prose and is kept even here: cutting it would be the
      permanent loss described below, wearing a streaming excuse.
    * ``False`` -- a BUFFERED surface that sends once (Slack's extraction, Webex's
      final answer, the final seal of Discord, Telegram, Teams and WeCom, and this
      module's own zero-widget path). Such a caller cannot tell a live fragment
      from the assistant's prose, and cutting prose is PERMANENT data loss: a reply
      ending ``see the [OPTIONS section`` must keep its last four words.

    The default is ``False`` because the two failure directions are not
    symmetric -- a needless keep flashes reserved markup for one frame, a needless
    cut deletes text nobody can recover -- so a caller that forgets degrades
    toward the cosmetic failure. Every streaming caller states ``True``
    explicitly, which is also what makes the data-loss choice greppable.

    Stripping a genuine steering frame is ``TurnDriver``'s job and happens before
    a renderer sees the text.
    """
    text = relocate_glued_tail_marker(text)
    match = OPTIONS_RE_TRAILER.search(text)
    if match:
        choices = option_labels(match.group("labels"))
        return text[: match.start()].rstrip(), choices
    if hide_partial:
        idx = text.rfind("[OPTIONS")
        # "Holds no CLOSER at all", over the whole ``MARKER_CLOSERS`` set rather
        # than ASCII ``]`` alone. A tail that already holds a closer is not in
        # flight: either it reads as a marker, in which case the search above
        # took it, or the grammar declined it and it is PROSE -- which is the
        # rule ``test_hide_partial_does_not_touch_a_closed_bracket_elsewhere``
        # already pins for ASCII. Spelling it ASCII-only made that rule miss a
        # marker whose only closers are lookalikes (``[OPTIONS: 【重要】修复 |
        # 跳过】``), and the cut there is the permanent kind described below:
        # a Discord or Telegram steer seal's ``self._buf = [body]`` reseat
        # would show the leading prose with the entire option list deleted and
        # no pills to recover it from. Widening here can only ever KEEP more
        # text, never cut more.
        #
        # Not the same question as ``split_trailing_protocol_suffix``'s probe,
        # which asks "is this tail COMPLETE?" and must stay ASCII-only (see the
        # comment there): presence of a closer is not completeness, but it is
        # conclusive evidence of not-in-flight, and only the latter is asked
        # here. The two checks differ because the questions differ.
        if idx != -1 and not any(c in text[idx:] for c in MARKER_CLOSERS):
            # Judge the fragment against the grammar it would have to satisfy,
            # not by substring presence alone. :data:`OPTIONS_RE_TRAILER` opens
            # ``[OPTIONS:`` -- once any byte other than ``:`` follows the
            # substring, no later bytes can complete a marker there, so the
            # fragment is the assistant's PROSE and holding it back protects
            # nothing. It costs plenty: the trim point is wherever the quoted
            # token sits, everything after it to buffer end goes with it, and
            # when no ``]`` ever arrives a steer seal re-trims too, so the
            # transient-frame consolation above does not apply. The directive
            # seam follows the same rule: a marker counts only if it READS as
            # one, not by substring. Only the tail-most occurrence can be
            # mid-flight -- a stream appends, so text after an opener means
            # that opener was never in flight -- which is why one viability
            # check here beats walking earlier occurrences.
            tail = text[idx + len("[OPTIONS") :]
            if not tail or (tail.startswith(":") and not crosses_line(tail)):
                # A LINE-LEADING Markdown wrapper run abutting the fragment is
                # part of the marker-to-be (``**[OPTIONS: A``): cutting at the
                # ``[`` alone publishes a stray ``**`` on this frame. Widen the
                # cut with the same rule the grammar and
                # ``split_trailing_protocol_suffix`` apply, so every backend
                # partial path agrees; a mid-line run is prose and stays.
                return text[: _leading_wrapper_start(text, idx)].rstrip(), []
    return text, []


def render_options_as_text(text: str, capabilities: TransportCapabilities) -> str:
    """Rewrite a trailing ``[OPTIONS:]`` trailer in *text* as numbered text.

    The whole trailer handling for a send that attaches no widget, so every such
    send shares one implementation instead of keeping a copy each. Two kinds of
    caller reach it:

    * a channel that renders no widget at all: Weixin, iMessage and Feishu. WeCom
      reaches the same outcome through its own ``_render_options_as_text``, for
      the ``hide_partial`` reason below. WhatsApp's reply renderer does not call
      it: it strips the trailer instead, so a reply's choices are lost (a
      proactive WhatsApp send does reach it through the legs below).
    * a send that builds no widget even on a channel that could show one: the
      proactive legs in ``dashboard/messaging_api/channel_delivery.py``, the
      cross-surface reply mirror and its backfill of past answers
      (``dashboard/chat_mirror.py``). ``transport.send_message`` takes no choices,
      so there is no button for a choice to go on.

    Every choice is numbered, whatever ``capabilities.max_buttons`` says. Keeping
    the first ``max_buttons`` for a widget, as :func:`apply_options_cap` does,
    would drop them here, because this function returns the body only. The
    numbering and the join are :func:`format_overflow` and the same separator
    rule the widget path uses, so the sanitising cannot drift between the two.

    Parsing is :func:`split_options_trailer`, at its buffered default: these
    callers do not stream, they send whole text once, so an unfinished
    ``[OPTIONS`` tail is the assistant's prose here and is kept. The one
    zero-widget channel that DOES stream (WeCom) asks for ``hide_partial=True`` on
    its live frames, in its own ``wecom.renderer._render_options_as_text``, where
    the cost is a transient flash whose next frame replaces the bubble anyway.

    A matched-but-EMPTY trailer (``[OPTIONS: ]``) still has the marker stripped:
    ``split_options_trailer`` returns the body without it and no choices. With no
    match it hands back the text with only its trailing control-tag lines removed.

    Those lines (``<!-- keep-visible -->`` and its siblings) are peeled on both
    sides of the trailer: a tag after it would hide it from the end anchor, and a
    tag before it would be left as the body's last line. Complete tags only, as a
    buffered send reads them.
    """
    body, choices = split_options_trailer(strip_control_comments(text))
    body = strip_control_comments(body)
    if not choices:
        return body
    return _append_block(body, format_overflow(choices, start=0, capabilities=capabilities))


def take_back_buffered(buf: list[str], text: str) -> bool:
    """Take *text* off the end of a reply held whole until ``on_done``; whether it was there.

    For :meth:`Renderer.on_refusal_hop` on a renderer that sends nothing of the
    reply before the turn ends. Only an exact tail is cut: a buffer that does not
    end with *text* (the renderer added its own text inside it) keeps everything.
    """
    joined = "".join(buf)
    if not text or not joined.endswith(text):
        return False
    buf[:] = [joined[: len(joined) - len(text)]]
    return True


class Renderer(ABC):
    """Maps abstract ``OutputEvent``s onto a transport's native surface."""

    channel_type: str = ""
    #: Programmatic identity of the tool call ``on_tool_call`` is currently
    #: rendering (``OutputEvent.tool_name``), set by :meth:`dispatch` before the
    #: hook runs. ``on_tool_call`` receives the DISPLAY title; a renderer whose
    #: behaviour depends on which tool ran (Slack's ``wait`` stream rollover)
    #: reads this instead of matching the title. ``""`` when the transport sent
    #: no identity.
    current_tool_name: str = ""
    #: Whether the text before the tool call ``on_tool_call`` is rendering is
    #: still incomplete (``OutputEvent.text_held``), set by :meth:`dispatch`
    #: before the hook runs. True means its last run arrives later through
    #: :meth:`on_text_continuation`.
    tool_text_held: bool = False
    #: The whole command behind the raw-fallback title of the tool call
    #: ``on_tool_call`` is rendering (``OutputEvent.raw_title``), set by
    #: :meth:`dispatch` before the hook runs; ``""`` for a derived title.
    current_tool_raw_title: str = ""
    #: ``(server, tool)`` of the MCP tool the prompt ``on_prompt_choice`` is rendering
    #: asks about (``OutputEvent.mcp_server`` / ``tool_name``), set by :meth:`dispatch`
    #: for that one call and cleared after it, so a later direct call cannot show
    #: another tool's server. Never model-authored, unlike ``tool_title``.
    prompt_mcp_identity: tuple[str, str] = ("", "")
    #: The high-risk line of the prompt ``on_prompt_choice`` is rendering
    #: (``OutputEvent.notice`` on ``PROMPT_CHOICE``), set and cleared like
    #: :attr:`prompt_mcp_identity`; ``""`` for an ordinary prompt.
    prompt_notice: str = ""
    #: Whether a reason typed with a Deny of that prompt reaches the model
    #: (``OutputEvent.takes_reason``), set and cleared like :attr:`prompt_notice`.
    prompt_takes_reason: bool = False
    #: The driver's empty-turn verdict for the turn being finalized
    #: (``OutputEvent.notice`` on ``DONE``), set by :meth:`dispatch` before
    #: ``on_done`` runs. Non-empty means the turn closed with no assistant text
    #: and this is the sentence the user is owed; a renderer whose body is empty
    #: at ``on_done`` posts it where its bare placeholder would otherwise go, so
    #: a turn that produced nothing never reads as a finished reply. ``""`` for a
    #: turn that produced text, a cancelled turn, and every turn on a renderer
    #: that never received a ``DONE`` (a close after an exception).
    empty_turn_notice: str = ""
    #: Whether this renderer took back the text of the last refusal hop
    #: (:meth:`on_refusal_hop`), so a ``REFUSAL_KEPT`` puts it back here and
    #: nowhere else.
    refusal_taken: bool = False

    def __init__(self, capabilities: TransportCapabilities) -> None:
        self.capabilities = capabilities

    def redact_for_target(self, text: str) -> str:
        """Redact text against the form a target will display."""
        safe, _ = redact_for_display(text, _default_redactor)
        return safe

    def render_tables_for_target(
        self,
        text: str,
        *,
        final: bool = True,
        policy: str | None = None,
    ) -> str:
        """Apply a table policy to text about to be sent to this target.

        Call it on outbound bytes only. The turn's canonical text (what
        ``TurnDriver.run`` returns, and what the transcript and dashboard show)
        must not pass through here, or the conversion stops being a
        per-target presentation choice and becomes a rewrite of the answer.

        ``policy`` normally defaults to this target's declared ``table_mode``.
        A channel may override it for delivery framing (for example, changing
        an over-cap generated grid to cards), but must keep that fallback in
        this helper so post-transform display redaction cannot be bypassed.

        ``final=False`` while a turn is still streaming: a table whose last row
        may not have arrived yet is left raw rather than frozen half-built.
        """
        rendered, _ = self.render_tables_for_target_with_metadata(
            text,
            final=final,
            policy=policy,
        )
        return rendered

    def render_tables_for_target_with_metadata(
        self,
        text: str,
        *,
        final: bool = True,
        policy: str | None = None,
    ) -> tuple[str, bool]:
        """Render tables and report whether conversion generated a grid."""
        rendered, generated_grid = render_tables_with_metadata(
            text,
            policy=self.capabilities.table_mode if policy is None else policy,
            native_tables=self.capabilities.native_tables,
            final=final,
        )
        if rendered == text:
            return rendered, generated_grid

        # Cards join headers and values that the stream redactor saw on
        # separate table lines. Re-scan the display form at this last outbound
        # transform so a label/value pair cannot assemble an Authorization
        # header (or a formatted URL) after the channel-neutral pass.
        return self.redact_for_target(rendered), generated_grid

    def safe_raw_table_fallback(
        self,
        text: str,
        *,
        final: bool = True,
        policy: str | None = None,
    ) -> str | None:
        """Return display-safe raw text only when rendering reveals no new secret."""
        safe_raw = self.redact_for_target(text)
        rendered_safe_raw = render_tables(
            safe_raw,
            policy=self.capabilities.table_mode if policy is None else policy,
            native_tables=self.capabilities.native_tables,
            final=final,
        )
        if self.redact_for_target(rendered_safe_raw) != rendered_safe_raw:
            return None
        return safe_raw

    async def on_turn_start(self) -> None:
        """Called once before the provider stream begins. Default no-op."""
        return None

    async def on_person_wait(self) -> None:
        """Called when the agent is done for now and the turn waits for an open approval
        card: show the reply so far, and stop looking busy. Default no-op."""
        return None

    async def close(self) -> None:
        """Release whatever the renderer opened for this turn. Default no-op.

        Declared here because the shared pipeline's ``finally`` awaits it
        (``messaging/dispatch.py``, through a ``ChannelTurn.renderer`` still typed
        ``Any``). Naming it in the contract is what makes a channel's override
        signature checked, rather than a method the ABC never mentions that a
        channel could reshape with nothing noticing. Telegram's override takes an
        extra optional ``failure_reason``, which is a legal widening of this
        contract and stays a channel-local concern until the pipeline has a
        reason to carry one.

        Two rules for implementers:

        * It runs in a ``finally`` and is BEST-EFFORT. A caller must never let a
          failure here skip the session release — see the guard in
          ``drive_turn``, and note that the semaphore is keyed by SESSION, so a
          lost release wedges every later message in that conversation rather
          than only this turn.
        * It must tolerate being called when the turn never really started
          (``get_or_create`` can raise before the semaphore is held), so
          finalizing a placeholder that does not exist is not an error.
        """
        return None

    def localize_notice(self, notice: str) -> str:
        """The words this surface shows for a driver *notice* it gets as text.

        The driver states every notice in English and records that sentence; a
        surface whose users read another language overrides this to word it for
        them, as it already does for the ``DONE`` notice.
        """
        return notice

    @abstractmethod
    async def on_text_chunk(self, text: str) -> None:
        """Render a streamed assistant text chunk."""

    async def on_text_continuation(self, text: str) -> None:
        """Render the held end of the text that came before the last tool call.

        The default joins it to the stream like any other chunk, which is what
        every renderer that lays a turn's text end to end wants: the text it
        sees is byte for byte what it saw before the chunk was split off. A
        renderer that keeps each tool step's text apart (Slack folds the text
        before a call into that call's step) overrides this to add the run to
        the step it belongs to. ``text`` may be empty: the earlier text is
        complete as it stands.
        """
        if text:
            await self.on_text_chunk(text)

    async def retract_text(self) -> None:
        """Take back the text this turn has written: its attempt is being replayed.

        The shared pipeline calls this right before it replays a turn that a
        transient compaction failure abandoned, into this same renderer. It
        replays only when everything that attempt wrote was adapter control
        notices (``OutputEvent.control_notice``: "Compacting...", "Compacting
        failed: ..."), so the text taken back is those notices, which would
        otherwise sit above the replay's answer. The default keeps it; a renderer
        that buffers the forming reply, or shows it live, drops it here and keeps
        whatever it has already made final.
        """
        return None

    async def on_refusal_hop(self, text: str) -> bool:
        """Take back *text*, the refused model's text a refusal hop cut; whether it did.

        On a content-filter refusal kiro-cli streams the refused model's text,
        then a ``model_fallback`` hop, then the fallback's answer. The driver
        cuts the text since the last tool call from the reply (``RefusalHopText``)
        and hands it here, already sent as ``TEXT_CHUNK`` events. A renderer
        takes back only what it still holds unsent or can rewrite, and returns
        True; the default keeps what it showed and returns False. When nothing
        answers the hop, ``REFUSAL_KEPT`` puts the text back on a renderer that
        took it, through :meth:`on_text_chunk`.
        """
        return False

    @abstractmethod
    async def on_thinking(self, text: str) -> None:
        """Render a reasoning/thinking update."""

    @abstractmethod
    async def on_tool_call(
        self, tool_call_id: str, title: str, tool_kind: str = "", tool_purpose: str = ""
    ) -> None:
        """Render a tool call.

        Mirrors the native uniform ``EVENT_TOOL_CALL`` semantics: each call
        marks the previous task complete and starts a new in-progress task.
        """

    async def on_tool_result(self, tool_call_id: str, tool_status: str) -> None:
        """Record a tool call's TERMINAL outcome, so its card is honest.

        ``tool_status`` is one of ``acp.types.TERMINAL_TOOL_STATUSES``;
        "completed" is success and anything else ("failed" / "cancelled" /
        "canceled" / "refused") is a call that did not succeed. The default is a
        no-op: ``on_tool_call`` already marks the PREVIOUS task complete when the
        next call starts, so a renderer that does not distinguish outcomes keeps
        its existing behaviour. A renderer that wants per-call accounting (a
        failed card, an "N succeeded · M failed" summary) overrides this and
        keys the open call's finalization on the status instead of marking every
        card complete. Not abstract, for the same reason ``on_steer_consumed``
        is not: a channel that has nowhere to show an outcome owes nothing here.
        """
        return None

    async def on_tool_title(self, tool_call_id: str, title: str, raw_title: str = "") -> None:
        """Rename the card of a call already announced by ``on_tool_call``.

        A backend whose capabilities say ``refines_tool_call_titles`` names a call
        before its input has streamed ("Read", "Terminal") and sends its real
        title later; the driver sends that title here when it differs from the
        one it last sent for the call. ``raw_title`` is as on ``TOOL_CALL``.
        The default is a no-op, so a renderer that shows no per-call title keeps
        the first one; one that does renames that call's card in place and opens
        no new one.
        """
        return None

    @abstractmethod
    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        """Render an interactive approval/choice prompt (first-class).

        ``tool_title`` is the tool THIS request asks about, taken from the
        permission event itself, and ``tool_purpose`` is the purpose the matching
        ``tool_call`` declared. Name the tool from these, not from a remembered
        earlier ``on_tool_call``: a permission is not always immediately preceded
        by its own titled tool call, so a remembered name is the PREVIOUS tool's,
        and the operator would be consenting to something other than what they
        read. Both are defaulted, so a renderer that has no name to show stays
        valid; a renderer that keeps its own fallback should prefer these when
        they are non-empty and must not pair a supplied title with a remembered
        purpose from a different tool.

        ``tool_input`` is the tool's own arguments, already redacted, so a renderer
        can show WHAT is being approved rather than only its name. Declared with a
        safe default and passed unconditionally: a renderer that has nowhere to put
        it ignores the argument, which keeps the call site free of a capability
        probe. ``""`` means the provider supplied no detail, never "no arguments".
        """

    @abstractmethod
    async def on_compaction(self, context_usage_pct: float) -> None:
        """Render a context-compaction notice."""

    @abstractmethod
    async def on_done(self, stop_reason: str = "") -> None:
        """Finalize the turn (close any open stream)."""

    async def on_steer_consumed(self, summary: str = "") -> None:
        """kiro-cli folded a mid-turn steer at a generation boundary.

        ``summary`` is parsed from the suppressed inline protocol marker. The
        default is a no-op; channels that split the continuation can render a
        native acknowledgement without ever receiving the raw marker text.
        """
        return None

    async def dispatch(self, event: OutputEvent) -> None:
        """Route ``event`` to the matching ``on_*`` handler."""
        if event.kind == TEXT_CHUNK:
            if event.continues_segment:
                await self.on_text_continuation(event.text)
            else:
                await self.on_text_chunk(event.text)
        elif event.kind == THINKING:
            await self.on_thinking(event.text)
        elif event.kind == TOOL_CALL:
            self.current_tool_name = event.tool_name or ""
            self.tool_text_held = event.text_held
            self.current_tool_raw_title = event.raw_title
            await self.on_tool_call(
                event.tool_call_id, event.title, event.tool_kind, event.tool_purpose
            )
        elif event.kind == TOOL_RESULT:
            if runtime_fabric_on():
                from kiro_crew.hook_audit_fabric import ahead_of_hooks  # noqa: PLC0415 -- on only

                # The call's hooks come next, with them the audit line of a command.
                await ahead_of_hooks(self.on_tool_result(event.tool_call_id, event.tool_status))
                return
            await self.on_tool_result(event.tool_call_id, event.tool_status)
        elif event.kind == TOOL_TITLE:
            await self.on_tool_title(event.tool_call_id, event.title, event.raw_title)
        elif event.kind == PROMPT_CHOICE:
            self.prompt_mcp_identity = (event.mcp_server, event.tool_name)
            self.prompt_notice = event.notice
            self.prompt_takes_reason = event.takes_reason
            try:
                await self.on_prompt_choice(
                    event.options,
                    event.request_id,
                    event.title,
                    event.tool_purpose,
                    event.tool_input,
                )
            finally:
                self.prompt_mcp_identity = ("", "")
                self.prompt_notice = ""
                self.prompt_takes_reason = False
        elif event.kind == COMPACTION:
            await self.on_compaction(event.context_usage_pct)
        elif event.kind == DONE:
            self.empty_turn_notice = event.notice or ""
            await self.on_done(event.stop_reason)
        elif event.kind == STEER_CONSUMED:
            await self.on_steer_consumed(event.text)
        elif event.kind == REFUSAL_HOP:
            self.refusal_taken = await self.on_refusal_hop(event.text)
        elif event.kind == REFUSAL_KEPT:
            if self.refusal_taken:
                self.refusal_taken = False
                await self.on_text_chunk(event.text)
        else:
            raise ValueError(f"unknown output event kind: {event.kind!r}")


class SilentRenderer(Renderer):
    """Renders nothing. The enforcement half of a dashboard channel disconnect.

    Disconnecting a channel means "stop talking to me there". Slack enforces that
    on its own dedicated streaming mirror, via the ``slack_mirror_is_paused``
    gates in the dashboard turn loop. Every OTHER channel drives its turns
    through the shared inbound pipeline instead, where the reply is written by
    the channel's own :class:`Renderer` — a path the dashboard never touches. So
    without this substitution a stored pause for a non-Slack conversation has
    nothing to gate, and a disconnected channel keeps answering as if it were
    still connected.

    ``dispatch.drive_turn`` substitutes this for the real renderer when the
    conversation is disconnected. The turn STILL RUNS and the inbound message
    still lands in the session: the binding is retained by design, and the
    dashboard is where that user is now working. Only the writes back to the
    muted conversation are dropped. ``on_turn_start`` inherits the base no-op, so
    no typing indicator is ever opened; ``close`` overrides only to tolerate a
    widened signature, because there is nothing to finalize either way.

    ``on_prompt_choice`` is dropped like the rest, matching the Slack gate that
    withholds the linked approval prompt from a disconnected thread: the
    dashboard renders the same prompt, and soliciting a decision in the
    conversation the user just left would ask where they are not looking.
    """

    def __init__(self, capabilities: Any = None, channel_type: str = "") -> None:
        # Typed loosely and defaulted, unlike the base: this is a SUBSTITUTE built
        # from whatever renderer the channel supplied, and it must not fail to
        # substitute because that object lacks `capabilities`. Nothing here reads
        # the value -- every handler is a no-op -- so it is only carried so the
        # object still satisfies the base contract for anyone who inspects it.
        super().__init__(capabilities)
        self.channel_type = channel_type

    async def close(self, *args: Any, **kwargs: Any) -> None:
        """Tolerate a channel's WIDENED close signature.

        The base declares a no-arg ``close``, but widening it is legal and
        Telegram does exactly that (``close(failure_reason=...)``) -- and its
        ``finally`` calls it that way unconditionally. Since this class stands in
        for whatever renderer the channel built, a strict signature here would
        turn a disconnected Telegram turn into a ``TypeError`` in a ``finally``.
        There is nothing to finalize either way: nothing was ever opened.
        """
        return None

    async def on_text_chunk(self, text: str) -> None:
        return None

    async def on_thinking(self, text: str) -> None:
        return None

    async def on_tool_call(
        self, tool_call_id: str, title: str, tool_kind: str = "", tool_purpose: str = ""
    ) -> None:
        return None

    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        return None

    async def on_compaction(self, context_usage_pct: float) -> None:
        return None

    async def on_done(self, stop_reason: str = "") -> None:
        return None
