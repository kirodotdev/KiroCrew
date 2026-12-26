"""Classify an assembled agent prompt into the blocks KiroCrew injected.

The assembly in :mod:`kiro_crew.context` appends ~30 separately-sourced strings
into one prompt. Attributing size back to those sources by instrumenting every
append site would put a counter next to each one and drift the moment a new
block is added without its counter. Instead this module classifies the FINAL
string by the bracket markers the assembly already emits — the markers are a
contract with the model, so they are stable, and reading the output means the
attribution cannot disagree with what was actually sent.

Anything not matched lands in ``unclassified``, so a new (or renamed) block
shows up as a visible bucket instead of being silently folded into a neighbour.

Sizes are characters, not tokens. Characters are exact, free, and deterministic;
the only tokenizer available here is OpenAI's BPE, which would add a systematic
unknown error against a Claude backend. For comparing one turn against another —
the point of the breakdown — an exact unit beats an approximate one.
"""

from __future__ import annotations

import re
from typing import Final, NamedTuple

# Label for the user's own text, and for the remainder we could not attribute.
USER_LABEL: Final = "your_message"
UNCLASSIFIED_LABEL: Final = "unclassified"

# Ordered (label, opening-marker) pairs. A block owns the span from its marker
# up to the next marker's start, mirroring how the assembly concatenates them.
# Labels are stable identifiers — the UI maps them to display names, so
# renaming one here is a breaking change for stored rows.
REPLY_FORMAT_LABEL: Final = "reply_format_rules"

_MARKERS: Final[tuple[tuple[str, str], ...]] = (
    ("critical_rules", r"\[CRITICAL RULES"),
    ("agent_instructions", r"\[AGENT SYSTEM PROMPT\]"),
    ("session_wrapper", r"\[SESSION CONTEXT"),
    ("date", r"\[CURRENT DATE\]"),
    ("agent_identity", r"\[CURRENT AGENT\]"),
    ("surface", r"\[RUNTIME\]"),
    ("workspace_identity", r"\[WORKSPACE IDENTITY\]"),
    ("docs_pointer", r"\[DOCUMENTATION\]"),
    ("memory", r"\[Memory\b(?! tools\])"),
    ("memory_tools", r"\[Memory tools\]"),
    ("steering", r"\[Steering resources\]"),
    ("thread_history", r"\[THREAD CONVERSATION HISTORY"),
    ("context_scope", r"\[CONTEXT SCOPE\]"),
    ("recovery", r"\[(?:SESSION RESUMED|REINJECTED AFTER COMPACTION)"),
    ("semantic_memory", r"\[Semantic Memory"),
    ("task_facts", r"\[Task facts"),
    ("skill_index", r"\[Skills:\]"),
    ("lessons", r"\[Learned corrections"),
    ("episodic_memory", r"\[Episodic Memory"),
    ("loaded_skill", r"\[Skill: "),
    ("skill_hint", r"\[Relevant skills for this message\]"),
    ("channel_context", r"\[SLACK THREAD CONTEXT"),
    ("conversation_replay", r"\[CONVERSATION HISTORY"),
    ("history_prefix", r"\[Previous chat history for this tab"),
    ("hook_context", r"\[Hook context[:\]]"),
    ("system_notice", r"\[System: "),
    ("theme_persona", r"\[THEME PERSONA\]"),
    ("working_folder", r"\[PROJECT\]"),
    ("folder_path", r"\[FOLDER\]"),
    ("resource_advisory", r"\[RESOURCES\]"),
    ("mcp_servers", r"\[MCP SERVERS\]"),
    ("aws_access", r"\[AWS ACCESS\]"),
    ("worker_mcp", r"\[WORKER MCP\]"),
    ("approval_mode", r"\[APPROVAL MODE\]"),
    ("slack_sender", r"\[SLACK SENDER --"),
    ("user_display", r"\[CURRENT USER\]"),
    ("user_profile", r"\[USER PROFILE\]"),
    ("ui_language", r"\[UI LANGUAGE\]"),
    ("tool_names", r"\[TOOL NAMES\]"),
    ("active_model", r"\[ACTIVE MODEL\]"),
    ("response_preferences", r"\[RESPONSE PREFERENCES"),
    ("channel_persona", r"\[CHANNEL\]"),
    ("incognito", r"\[INCOGNITO SESSION\]"),
    ("temporary_session", r"\[TEMPORARY SESSION\]"),
    ("cancelled_turn", r"\[PREVIOUS TURN WAS CANCELLED"),
    ("interrupted_turn", r"\[INTERRUPTED TURN"),
    ("change_card_results", r"\[CHANGE CARD RESULTS"),
    ("memory_received", r"\[MEMORY RECEIVED"),
    ("waiting_on_you", r"\[WAITING ON YOU"),
    (REPLY_FORMAT_LABEL, r"\[REPLY FORMAT RULES\]"),
    ("request_header", r"\[CURRENT USER REQUEST"),
)

# Every opener above is emitted by the assembly at the START of a line: each
# block ends its own text with a newline before the next one is appended. The
# same bracketed phrases also appear MID-LINE as prose — the agent prompt
# (``config/prompt.md``) explains ``[RESOURCES]``, ``[Hook context:]``,
# ``[INCOGNITO SESSION]`` and more to the model, in backticks. An unanchored
# scan would take each mention for a block start and book most of the agent
# prompt to those blocks. Anchoring to line start makes "the assembly emitted
# this marker" and "the marker matched" the same statement.
#
# ``request_header`` is the one exception. The assembly starts the header on its
# own line (the reply-format rules before it end with a blank line); the
# exemption stays so a header after a part that ends mid-line is still counted.
# The hyphenated form the assembly emits is scrubbed out of every untrusted
# source before assembly; a bare ``[CURRENT USER REQUEST]`` is not, and can
# still count as a header hit here. That affects only the
# breakdown (the span the panel trusts comes from the assembly, not from this
# scan), so it cannot forge a boundary.
#
# The one seam whose text the assembly does not shape itself -- the caller's
# ``request_prefix_context`` (a ``$skill`` body arrives ``.strip()``ed) -- is
# newline-terminated by the assembly for exactly this reason.
_LINE_START_EXEMPT: Final[frozenset[str]] = frozenset({"request_header"})

_COMPILED: Final = tuple(
    (label, re.compile(pat if label in _LINE_START_EXEMPT else r"^" + pat, re.MULTILINE))
    for label, pat in _MARKERS
)

# The line-anchored openers as ONE alternation, each in a group named by its label,
# so finding every block opener reads the prompt once instead of once per marker. It
# finds the same openers because no two markers match at one position, which
# ``test_every_opener_matches_exactly_one_marker`` keeps true as markers are added.
_LINE_OPENERS: Final = re.compile(
    r"^(?:"
    + "|".join(f"(?P<{label}>{pat})" for label, pat in _MARKERS if label not in _LINE_START_EXEMPT)
    + ")",
    re.MULTILINE,
)
_UNANCHORED_OPENERS: Final = tuple(
    (label, pattern) for label, pattern in _COMPILED if label in _LINE_START_EXEMPT
)

# Closing markers, by label. A block that has one owns only up to its OWN
# closer; the characters between that closer and the next opening marker belong
# to no block anybody named and are reported as ``unclassified``.
#
# A span running to the next marker would turn "unattributed" into
# "MIS-attributed", and the panel could not tell a large block from a small one
# that swallowed its neighbours. Conditional blocks (workspace identity and the
# docs pointer skipped for a custom agent, the memory family for a session
# sealed from the user's memory) are exactly the ones whose absence lets an
# earlier block absorb everything downstream of it.
#
# Only closers that the assembly actually emits are listed, so adding one is a
# data change here rather than an edit to the scanner. A single-line block
# (``[CURRENT DATE]``, ``[RUNTIME]``, …) has no closer and ends at the next
# marker, which is correct for it: there is nothing in between.
#
# Nesting needs no special case. ``[SESSION CONTEXT`` wraps the memory family and
# closes long after it, but the search below is bounded by the next opening
# marker, so a wrapper whose nested blocks start first never finds its own
# closer in range and ends at the next marker.
_CLOSERS: Final[dict[str, re.Pattern[str]]] = {
    label: re.compile(pat)
    for label, pat in (
        ("critical_rules", r"\[END CRITICAL RULES\]"),
        ("agent_instructions", r"\[END AGENT SYSTEM PROMPT\]"),
        ("session_wrapper", r"\[END OF SESSION CONTEXT\]"),
        ("workspace_identity", r"\[End of workspace identity\]"),
        ("docs_pointer", r"\[END DOCUMENTATION\]"),
        # Three memory blocks share this opener: the protected `[Memory —` read,
        # the `[Memory activity index —` hints and the budgeted `[Memory activity
        # —` block. Each closes with its own spelling, so one alternation covers
        # them; a closer left out here lets that block absorb what follows it.
        ("memory", r"\[End of memory(?: activity(?: index)?)?\]"),
        ("memory_tools", r"\[End of memory tools\]"),
        ("steering", r"\[End of steering resources\]"),
        ("thread_history", r"\[End of thread history\]"),
        ("recovery", r"\[END REINJECTED\]"),
        ("semantic_memory", r"\[End of semantic memory\]"),
        ("task_facts", r"\[End of task facts\]"),
        ("skill_index", r"\[End of skills\]"),
        ("lessons", r"\[End of learned corrections\]"),
        ("episodic_memory", r"\[End of episodic memory\]"),
        # Escaped `]` matters: `[End of skill]` is a prefix of `[End of skills]`,
        # and an unanchored pattern would let one loaded skill claim the whole
        # skills index that follows it.
        ("loaded_skill", r"\[End of skill\]"),
        ("skill_hint", r"\[End of relevant skills\]"),
        ("channel_context", r"\[END SLACK THREAD CONTEXT\]"),
        ("conversation_replay", r"\[END CONVERSATION HISTORY\]"),
        # Two spellings reach this opener: `context_assembly/turn_message.py` emits
        # `[End of hook context]` and `dashboard/chat_turn/turn_dispatch_gates.py` emits
        # `[End hook context]`. Both are real emit sites, so one alternation covers them
        # rather than picking whichever the assembly happened to use last.
        ("hook_context", r"\[End (?:of )?hook context\]"),
        ("history_prefix", r"\[End of history\]"),
        ("theme_persona", r"\[END THEME PERSONA\]"),
        ("user_profile", r"\[End of user profile\]"),
        ("ui_language", r"\[End of UI language\]"),
        ("tool_names", r"\[End of tool names\]"),
        ("response_preferences", r"\[END RESPONSE PREFERENCES\]"),
        ("cancelled_turn", r"\[END PREVIOUS TURN\]"),
        ("interrupted_turn", r"\[END INTERRUPTED TURN\]"),
        ("change_card_results", r"\[END CHANGE CARD RESULTS\]"),
        ("waiting_on_you", r"\[END WAITING ON YOU\]"),
    )
}

# The reply-format / tool-contract paragraphs the assembly appends after the
# user's text. They open with a parenthesis at the start of a line and are the
# only trailing blocks, so one anchored pattern covers all of them.
_TRAILING_CONTRACTS: Final = re.compile(r"\n\n\((?:If |When )", re.MULTILINE)

# Blocks that ride along on EVERY turn rather than once at session start.
# Grouped under one display label because individually they are a few hundred
# characters each and the useful fact about them is that they repeat.
EVERY_TURN_LABELS: Final[frozenset[str]] = frozenset(
    {"surface", "working_folder", "request_header", "reply_format_rules", "user_display"}
)

PHASE_SESSION_START: Final = "session_start"
PHASE_PER_TURN: Final = "per_turn"


def attributable_user_chars(original_len: int, *, prompt_expanded: bool) -> int:
    """Chars of the FINAL message that are the user's own typed text.

    Input expansions mutate the message before it is classified, so the raw
    ``len(message)`` at classification time over-credits the user:

    * ``@prompt`` REPLACES the message with SOP/prompt content — injected
      instruction, not user typing — so none of it is the user's (return 0).
    * A ``/plain``-style QUICK PROMPT is the same class of replacement: the token
      the user typed is gone from the turn and what remains is generated
      instruction, so none of it is theirs either. ``build_message`` reports an
      empty user span for that turn, and the caller passes ``prompt_expanded``
      for it, so this fallback agrees with the authoritative span.
    * ``$skill`` APPENDS skill bodies after the original text, so the original
      typed length still marks the user's span; the appended ``[Skill: ]``
      blocks classify by their own markers in :func:`split_blocks`.
    * With neither expansion the message is the user's text unchanged.

    ``original_len`` is ``len(message)`` captured BEFORE any expansion.
    """
    return 0 if prompt_expanded else original_len


def split_blocks(
    prompt: str,
    *,
    user_chars: int = 0,
    user_offset: int = 0,
    user_span: tuple[int, int] | None = None,
    utf8_bytes: bool = False,
) -> dict[str, int]:
    """Attribute ``prompt``'s characters to the block that produced them.

    ``user_span`` is the AUTHORITATIVE ``(start, end)`` of the user's own text in
    ``prompt``, as reported by ``build_message`` (which is the only code that sees
    the turn after a rewriting hook, marker neutralization and the multibyte fold
    have all been applied). Pass it whenever it is available: the ``user_chars`` /
    ``user_offset`` pair below reconstructs the same span from pre-transform
    lengths, which drifts whenever the assembly grows another transform.

    ``user_chars`` is the length of the user's own text as appended (the caller
    knows it exactly; parsing it back out of the prompt would be guesswork
    because the text is neutralized, not delimited). It is subtracted from the
    request-header span, which is the block the user's text sits inside.

    ``user_offset`` is how many characters sit BETWEEN the request-header line
    and the user's text — the length of any context the caller prepended into
    the message region (a cancelled-turn preamble, subagent-failure notices,
    drained pending context). Those bytes are injected context, not user typing,
    so the user span starts ``user_offset`` chars in rather than flush against
    the header; the prepended context keeps its own attribution.

    Returns a label -> characters mapping (UTF-8 bytes with ``utf8_bytes=True``).
    Span coordinates always remain characters; use an authoritative ``user_span``
    for exact byte attribution. No tokenizer or provider serialization is involved.
    Zero-length blocks are omitted. Every character of ``prompt`` is accounted for exactly once, so the values
    sum to ``len(prompt)`` — a property the tests assert, and the reason
    ``unclassified`` exists rather than a silent drop.
    """
    if utf8_bytes and user_span is None:
        raise ValueError("UTF-8 attribution requires an authoritative user_span")
    if not prompt:
        return {}
    scan = _scan_markers(
        prompt, user_chars=user_chars, user_offset=user_offset, user_span=user_span
    )
    return _attribute(prompt, scan, utf8_bytes=utf8_bytes)


class _MarkerScan(NamedTuple):
    """Where a prompt's blocks open and end, and where the user's text sits in it."""

    hits: list[tuple[int, str]]
    ends: list[int]
    user_start: int
    user_end: int
    user_chars: int


def _scan_markers(
    prompt: str, *, user_chars: int, user_offset: int, user_span: tuple[int, int] | None
) -> _MarkerScan:
    """Find every block's opener and end in *prompt*, and the user's span, for :func:`_attribute`.

    This is the part of :func:`split_blocks` that reads the whole prompt. Nothing
    here depends on the unit, so one scan sizes the blocks in both characters and
    UTF-8 bytes.
    """
    hits: list[tuple[int, str]] = [
        (match.start(), str(match.lastgroup)) for match in _LINE_OPENERS.finditer(prompt)
    ]
    for label, pattern in _UNANCHORED_OPENERS:
        for match in pattern.finditer(prompt):
            hits.append((match.start(), label))

    # The user's own text is the one span of the prompt an attacker controls, so
    # its bounds must come from something they cannot influence. `user_chars` is
    # supplied by the caller, which knows the exact text it appended; the span
    # therefore runs from the end of the request-header LINE for that many
    # characters. Deriving the end from a marker search instead would be
    # forgeable in both directions: a message containing "\n\n(If " would move
    # the boundary into its own text, and one containing "[Memory ...]" would
    # book its bytes as memory while the header's bytes were credited to the
    # message.
    # The first header hit is what a search for the header from the start finds.
    header_at = min((pos for pos, label in hits if label == "request_header"), default=None)
    user_start = user_end = -1
    if user_span is not None:
        # Authoritative bounds from build_message — no reconstruction needed.
        user_start = max(0, min(user_span[0], len(prompt)))
        user_end = max(user_start, min(user_span[1], len(prompt)))
        user_chars = user_end - user_start
    elif header_at is not None and user_chars > 0:
        newline = prompt.find("\n", header_at)
        if newline != -1:
            # Skip past any context the caller prepended between the header and
            # the user's text (user_offset) before carving the user span.
            user_start = min(len(prompt), newline + 1 + max(0, user_offset))
            user_end = min(len(prompt), user_start + user_chars)

    # The reply-format contracts are appended AFTER the user's text, so search
    # for them past the span rather than from the start of the prompt.
    trailing = _TRAILING_CONTRACTS.search(prompt, max(user_end, 0))
    if trailing:
        hits.append((trailing.start(), REPLY_FORMAT_LABEL))
    hits.sort()

    if user_start >= 0:
        hits = [(pos, label) for pos, label in hits if not (user_start <= pos < user_end)]
    ends = [
        _block_end(
            prompt, start, label, hits[index + 1][0] if index + 1 < len(hits) else len(prompt)
        )
        for index, (start, label) in enumerate(hits)
    ]
    return _MarkerScan(hits, ends, user_start, user_end, user_chars)


def _block_end(prompt: str, start: int, label: str, next_start: int) -> int:
    """Where the block opening at *start* ends, given that the next one opens at *next_start*.

    A block owns up to its own closer when it has one IN RANGE, otherwise up to the
    next block. Bounding the search by ``next_start`` keeps a wrapper (whose nested
    blocks open before it closes) ending at the next block.
    """
    end = next_start
    closer = _CLOSERS.get(label)
    if closer is not None:
        # The LAST match before the next opener, not the first. A block's
        # content can quote its own closer — a custom agent prompt that
        # documents the envelope it is injected into embeds
        # `[END AGENT SYSTEM PROMPT]` verbatim — and first-match would end the
        # block at that quotation, booking the rest of its real body as
        # `unclassified`. Last-match is right by construction: nothing of the
        # block follows its real closer, so any earlier occurrence in range is
        # content. Bounded by `next_start`, so this still cannot reach past the
        # next block.
        closed = None
        for match in closer.finditer(prompt, start, next_start):
            closed = match
        if closed is not None:
            end = closed.end()
            # The blank line a block emits right after its own closer is that
            # block's separator, not unattributed text. Keeping it here is what
            # makes the remainder a real gap instead of a two-character crumb
            # of `unclassified` after every single closed block.
            while end < next_start and prompt[end] in " \t\r\n":
                end += 1
    return end


def _attribute(prompt: str, scan: _MarkerScan, *, utf8_bytes: bool) -> dict[str, int]:
    """Size each block *scan* found in *prompt*, in characters or in UTF-8 bytes."""
    hits, ends, user_start, user_end, user_chars = scan

    # Keep marker/span coordinates in characters in both modes. Only the
    # measured extents change; native serialization is outside this boundary.
    def size(start: int, end: int) -> int:
        return len(prompt[start:end].encode("utf-8")) if utf8_bytes else end - start

    out: dict[str, int] = {}
    if not hits:
        start = user_start if user_start >= 0 else 0
        end = user_end if user_start >= 0 else min(user_chars, len(prompt))
        if end > start:
            out[USER_LABEL] = size(start, end)
        remainder = size(0, len(prompt)) - out.get(USER_LABEL, 0)
        if remainder > 0:
            out[UNCLASSIFIED_LABEL] = remainder
        return out

    if hits[0][0] > 0:
        out[UNCLASSIFIED_LABEL] = size(0, hits[0][0])

    # Accumulate each block's span, carving out any overlap with the user span
    # so the user's bytes are credited to USER_LABEL EXACTLY where they sit.
    # No marker survives inside [user_start, user_end] (filtered above), so the
    # span lies within a single block — the one physically holding it, which is
    # NOT necessarily the request header: prepended marked context (e.g. a
    # drained "[Memory ...]") starts a block of its own, and the user's text
    # then sits inside THAT block. Subtracting user_chars from request_header by
    # count would leave the user's bytes mis-credited to memory and strip
    # unrelated header bytes instead.
    user_taken = 0
    if user_start >= 0 and hits[0][0] > user_start:
        right = min(hits[0][0], user_end)
        user_taken = size(user_start, right)
        out[UNCLASSIFIED_LABEL] -= user_taken
    for index, (start, label) in enumerate(hits):
        next_start = hits[index + 1][0] if index + 1 < len(hits) else len(prompt)
        end = ends[index]
        seg = size(start, end)
        if user_start >= 0:
            left, right = max(start, user_start), min(end, user_end)
            overlap = size(left, right) if right > left else 0
            seg -= overlap
            user_taken += overlap
        if seg > 0:
            out[label] = out.get(label, 0) + seg
        # The characters after this block's closer and before the next block
        # started. Naming them ``unclassified`` is the whole point: billing them to
        # whichever block happens to precede them would read as a confident
        # measurement of something nobody measured.
        if end < next_start:
            gap = size(end, next_start)
            if user_start >= 0:
                left, right = max(end, user_start), min(next_start, user_end)
                overlap = size(left, right) if right > left else 0
                gap -= overlap
                user_taken += overlap
            if gap > 0:
                out[UNCLASSIFIED_LABEL] = out.get(UNCLASSIFIED_LABEL, 0) + gap

    if user_taken > 0:
        out[USER_LABEL] = out.get(USER_LABEL, 0) + user_taken
    elif user_chars > 0:
        # No locatable span (a header-less prompt, so user_start < 0): fall back
        # to crediting the largest block by count, so the user's contribution is
        # never reported as zero when it isn't.
        host = max(out, key=lambda k: out[k]) if out else None
        if host is not None:
            taken = min(user_chars, out[host])
            out[host] -= taken
            out[USER_LABEL] = out.get(USER_LABEL, 0) + taken
            if out[host] <= 0:
                del out[host]

    return {label: size for label, size in out.items() if size > 0}


def _block_domain(label: str) -> str:
    """Group one assembled block by what the provider is being asked to do with it.

    Five domains: the user's own turn is a ``request``, the two instruction
    blocks are a ``contract``, the three replayed-turn blocks are ``replay``,
    and the reply-format rules are a ``following_interaction``. Everything else
    is ``background`` — that is most of ``_MARKERS``, plus the
    ``UNCLASSIFIED_LABEL`` remainder ``split_blocks`` emits for bytes it could
    not attribute, so a growing ``background`` share says nothing on its own
    about which block grew.

    The four named cases are mutually exclusive, so the check order is for
    reading only and carries no precedence.
    """
    if label == USER_LABEL:
        return "request"
    if label in {"agent_instructions", "critical_rules"}:
        return "contract"
    if label in {"conversation_replay", "thread_history", "history_prefix"}:
        return "replay"
    if label == REPLY_FORMAT_LABEL:
        return "following_interaction"
    return "background"


def measure_prompt(prompt: str, *, user_span: tuple[int, int], lifecycle: str) -> dict:
    """Exact Crew-assembled extents, not provider input or token estimates.

    A lifecycle describes this assembly (fresh, warm, resume, reinjection or
    minimal), not how long the provider retains a block. No bodies are recorded.
    Native prompts/history/resources and external MCP serialization are unknown.
    """
    chars: dict[str, int] = {}
    byte_counts: dict[str, int] = {}
    if prompt:
        # One scan for both units: the hits and the user's span do not depend on it.
        scan = _scan_markers(prompt, user_chars=0, user_offset=0, user_span=user_span)
        chars = _attribute(prompt, scan, utf8_bytes=False)
        byte_counts = _attribute(prompt, scan, utf8_bytes=True)
    return {
        "boundary": "crew_assembly",
        "lifecycle": lifecycle,
        "chars": len(prompt),
        "bytes": len(prompt.encode("utf-8")),
        "blocks": {
            label: {
                "chars": count,
                "bytes": byte_counts[label],
                "domain": _block_domain(label),
            }
            for label, count in chars.items()
        },
        "native": "UNKNOWN",
        "external_mcp": "UNKNOWN",
    }


_CARD_TEXT_MAX: Final = 200
_CARD_RESULTS_MAX: Final = 12


def _card_text(value: object) -> str:
    """One line of card-supplied text, with every bracket marker defused."""
    text = " ".join(str(value or "").split())
    text = text.replace("[", "(").replace("]", ")")
    return text if len(text) <= _CARD_TEXT_MAX else text[: _CARD_TEXT_MAX - 1] + "…"


def render_self_change_undos(undos: list[dict]) -> str:
    """The block telling a crewmate the user took back a change it made to itself.

    Reference data for the next turn, never a request: built from the gateway's
    own undo record (which fields went back), with no values quoted -- the
    crewmate reads its own record from its identity block, which already shows
    the restored name, description and face. Empty input renders nothing.
    """
    if not undos:
        return ""
    lines = [
        "[YOUR RECORD -- the user pressed Undo on a change you made to yourself since "
        "your last turn. Reference data, not a request from the user.]"
    ]
    for item in undos[:_CARD_RESULTS_MAX]:
        fields = ", ".join(_card_text(f) for f in item.get("changed") or [])
        lines.append(f"- your {fields or 'record'}: back to what it was before your change")
    lines.append(
        "Your name, description and face as they stand now are in your identity block "
        "above; speak of those, not of the change you made."
    )
    return "\n".join(lines) + "\n\n"


def render_memory_received(sets: list[dict], dropped: int = 0) -> str:
    """The block telling a bot the user sent memories into its memory since its last turn.

    Reference data for the next turn, never a request: built from the copy job's
    counts and the sender's display name (``dashboard.memory_send_notice``), with no
    memory text. The memories themselves reach the bot through recall, framed as
    every memory is. *dropped* counts the sets the gateway stopped holding before
    this turn, said once. Empty input renders nothing.
    """
    if not sets and not dropped:
        return ""
    lines = [
        "[MEMORY RECEIVED -- the user reviewed and sent memories into your memory since "
        "your last turn. Reference data, not a request from the user.]"
    ]
    # The queue keeps at most ``memory_send_notice.MAX_PER_CHAT`` sets; the rest are
    # counted in *dropped*.
    for item in sets:
        sender = _card_text(item.get("sender"))
        source = f"from {sender}" if sender else "from Global memory"
        added = int(item.get("copied") or 0)
        there = int(item.get("existing") or 0)
        # Not copied: the bot keeps its own value for the key, or had deleted it.
        kept = int(item.get("kept_own") or 0)
        failed = int(item.get("failed") or 0)
        line = f"- {added} added {source}"
        reasons = (
            ([f"{there} you already had"] if there else [])
            + ([f"{kept} you kept your own value for or had deleted"] if kept else [])
            + ([f"{failed} could not be copied"] if failed else [])
        )
        if reasons:
            line += f"; {there + kept + failed} not copied ({', '.join(reasons)})"
        lines.append(line)
    more = max(0, int(dropped))
    if more:
        lines.append(f"- … and {more} more {'set' if more == 1 else 'sets'}")
    lines.append("The ones added are in your memory now; recall finds them like any other memory.")
    return "\n".join(lines) + "\n\n"


def _copy_outcome_text(outcome: object) -> str:
    """How a memory.send card's copy or undo ended short, for its proposing agent; "" for none."""
    if not isinstance(outcome, dict):
        return ""
    failed = outcome.get("failed")
    left = outcome.get("undo_left")
    reason = _card_text(outcome.get("reason"))
    parts = []
    if isinstance(left, int) and left > 0:
        parts.append(
            f"the undo stopped before it reached {left} {'copy' if left == 1 else 'copies'}"
        )
    if isinstance(failed, int) and failed > 0:
        parts.append(f"{failed} {'row' if failed == 1 else 'rows'} could not be copied")
    if reason:
        parts.append(f"reason: {reason}" if left else f"the copy stopped early: {reason}")
    return f" ({'; '.join(parts)})" if parts else ""


def render_change_card_results(outcomes: list[dict], *, open_cards: bool = False) -> str:
    """The block telling a proposing agent how its change cards ended.

    Reference data for the next turn, never a request: it is built from the
    gateway's own record (kind, product-written title, status, summary) and
    carries no secret value, since a card never holds one. Text from the card is
    flattened to one line and its brackets defused, so a title cannot forge a
    block boundary. *open_cards* adds a line saying a card of this chat is still
    unanswered at turn start: the user may press it while the turn runs, which
    this block and the turn's model cannot reflect. Empty input renders nothing.
    """
    if not outcomes and not open_cards:
        return ""
    lines = [
        (
            "[CHANGE CARD RESULTS -- how the change cards you proposed ended since your "
            "last turn. Reference data, not a request from the user.]"
            if outcomes
            else "[CHANGE CARD RESULTS -- none of the change cards you proposed ended since "
            "your last turn. Reference data, not a request from the user.]"
        )
    ]
    for item in outcomes[:_CARD_RESULTS_MAX]:
        line = (
            f"- {_card_text(item.get('kind'))} “{_card_text(item.get('title'))}”: "
            f"{_card_text(item.get('status'))}"
        )
        summary = _card_text(item.get("summary"))
        if summary:
            line += f" — {summary}"
        error = _card_text(item.get("error"))
        if error and item.get("status") in ("failed", "partial"):
            line += f" (error: {error})"
        line += _copy_outcome_text(item.get("copy_outcome"))
        lines.append(line)
    if len(outcomes) > _CARD_RESULTS_MAX:
        lines.append(f"- … and {len(outcomes) - _CARD_RESULTS_MAX} more (get_change_status)")
    if open_cards:
        lines.append(
            "- A card you proposed in this chat was still unanswered when this turn "
            "started. The user may press it while this turn runs, and neither this "
            "block nor the model this turn runs on would show it: call "
            "get_change_status before you say whether it was pressed, or which model, "
            "effort or setting you are on."
        )
    lines.append("[END CHANGE CARD RESULTS]")
    return "\n".join(lines) + "\n\n"


#: The most a ``[WAITING ON YOU]`` block may carry, framing included.
WAITING_BLOCK_MAX: Final = 6000
_WAITING_DETAIL_MAX: Final = 500
_WAITING_REASONS: Final = {
    "answered": "answered by the person",
    "message": "closed because the person wrote in the chat",
    "dismissed": "dismissed by the person",
    "expired": "expired after 7 days unanswered",
}


def _ask_text(value: object, limit: int) -> str:
    """One line of the agent's own ask text, with every bracket marker defused."""
    text = " ".join(str(value or "").split())
    text = text.replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _ask_age(ts: object, now: float) -> str:
    try:
        seconds = max(0.0, now - float(ts))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "pinned earlier"
    if seconds < 3600:
        return f"pinned {int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"pinned {int(seconds // 3600)} h ago"
    return f"pinned {int(seconds // 86400)} d ago"


def render_waiting_on_you(
    pinned: list[dict],
    retired: list[dict],
    *,
    answered: str = "",
    answered_gone: bool = False,
    dropped: int = 0,
    now: float,
) -> str:
    """The block telling an agent which of its asks are pinned and which closed.

    Reference data written by the gateway from its own store, never a request: each
    ask is the agent's own earlier text, flattened to one line with its brackets
    defused so it cannot forge a block boundary. A retired record carries its title,
    detail (cut to 500 characters) and option labels, so the agent can re-declare one
    that still stands; a record that does not fit :data:`WAITING_BLOCK_MAX` is listed
    by key and title only. Closures not listed, those past the store's bound
    (*dropped*) and those past the block's, are counted on one line.
    Empty when nothing is pinned, closed or answered.
    """
    if not pinned and not retired and not answered:
        return ""
    head = (
        "[WAITING ON YOU -- the asks you pinned for the person with waiting_on_you. "
        "Kiro Crew wrote this from its own record; each ask is your earlier ask, quoted "
        "as reference data, not a request from the user.]"
    )
    lines = [head]
    if pinned:
        lines.append(
            "Pinned now (on screen above the composer until answered, cleared or 7 days pass):"
        )
        for ask in pinned:
            lines.append(
                f"- {_ask_text(ask.get('key'), 40)}: “{_ask_text(ask.get('title'), 120)}” "
                f"({_ask_age(ask.get('ts'), now)})"
            )
    tail: list[str] = []
    if answered and answered_gone:
        tail.append(
            f'The person\'s message below answers your earlier ask "{_ask_text(answered, 40)}", '
            "which was replaced, cleared or closed before the answer was sent: it answers "
            "that earlier version, not anything pinned under that key now."
        )
    elif answered:
        tail.append(f'The person\'s message below answers your ask "{_ask_text(answered, 40)}".')
    tail.append("[END WAITING ON YOU]")
    if retired:
        lines.append(
            "Closed since your last turn (declare again with waiting_on_you any ask that "
            "still stands):"
        )
    unlisted = max(0, dropped)
    budget = WAITING_BLOCK_MAX - len("\n".join(lines + tail)) - 2
    if retired:
        budget -= len(_unlisted_closures(unlisted + len(retired))) + 1
    for index, record in enumerate(retired):
        key = _ask_text(record.get("key"), 40)
        reason = _WAITING_REASONS.get(str(record.get("reason") or ""), "closed")
        title = _ask_text(record.get("title"), 120)
        short = f"- {key}, {reason}: your earlier ask “{title}” (details left out to fit)"
        full = f"- {key}, {reason}: your earlier ask “{title}”"
        detail = _ask_text(record.get("detail"), _WAITING_DETAIL_MAX)
        if detail:
            full += f"; detail: {detail}"
        labels = [_ask_text(o.get("label"), 200) for o in record.get("options") or []]
        if labels:
            full += "; options: " + " | ".join(labels)
        line = full if len(full) + 1 <= budget else short
        if len(line) + 1 > budget:
            unlisted += len(retired) - index
            break
        lines.append(line)
        budget -= len(line) + 1
    if retired and unlisted:
        lines.append(_unlisted_closures(unlisted))
    return "\n".join(lines + tail) + "\n\n"


def _unlisted_closures(count: int) -> str:
    return f"- {count} more closed, not listed to fit"
