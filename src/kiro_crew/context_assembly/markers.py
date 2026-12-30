"""Marker and fence neutralization for untrusted prompt text.

Every untrusted payload the context builder places beside a trusted frame -- memory,
lessons, transcript rows, channel text, folder names, skill bodies, member briefings
-- is scrubbed here first, so text an agent or a third party wrote cannot close a
block early or forge one of the boundaries the model treats as authoritative. The
genuine frames are minted by the callers, after these scrubs run.

Two scrubs stay defined on :mod:`kiro_crew.context` because callers rebind them
there: ``_neutralize_structural_markers`` and ``_member_marker_spans``. Code in this
module reads both through the facade at call time. The ``[BOARD]`` tag screen
(``_board_safe_tag_name``) stays there too, beside the grant grammar it admits by.

New marker families, fences and normalizations belong here.
"""

from __future__ import annotations

import re
import unicodedata

# Delimiters that wrap untrusted Slack thread-parent text.
# The content is screened for injection and framed as UNTRUSTED DATA; these
# fence markers are also stripped from the content itself so a crafted parent
# message cannot forge the closing fence and "break out" of the block.
_THREAD_FENCE_OPEN = "<<<UNTRUSTED_THREAD_PARENT"
_THREAD_FENCE_CLOSE = ">>>END_UNTRUSTED_THREAD_PARENT"
_THREAD_FENCE_NEUTRALIZED = "[fence-marker-removed]"


def _fence_marker_regex(marker: str) -> re.Pattern[str]:
    """Compile a case-insensitive, separator-tolerant matcher for a fence marker.

    Each significant character of the marker may be separated by optional
    whitespace, and matching is case-insensitive. An underscore position is
    one separator run of any whitespace, underscore or hyphen, including an
    empty run: markers are matched on the normalized view, which removes
    default-ignorable characters and folds Unicode dashes to ``-``, so a
    separator may have been removed or folded before matching.

    The underscore run REPLACES the optional-whitespace joins on either side of
    it rather than sitting between them, so no two nullable classes are ever
    adjacent and matching stays linear in the input length.
    """
    separator = r"[\s_-]*"
    pieces: list[str] = []
    for ch in marker:
        if ch == "_":
            if pieces and pieces[-1] == r"\s*":
                pieces.pop()
            if not pieces or pieces[-1] != separator:
                pieces.append(separator)
            continue
        if pieces and pieces[-1] != separator:
            pieces.append(r"\s*")
        pieces.append(re.escape(ch))
    return re.compile("".join(pieces), re.IGNORECASE)


_THREAD_FENCE_OPEN_RE = _fence_marker_regex(_THREAD_FENCE_OPEN)
_THREAD_FENCE_CLOSE_RE = _fence_marker_regex(_THREAD_FENCE_CLOSE)

# Delimiters that wrap untrusted calendar/meeting metadata in a meetings agent's
# first message. Content inside the block is neutralized of every untrusted
# fence, so no fenced surface can close another surface's block either.
UNTRUSTED_CALENDAR_FENCE_OPEN = "<<<UNTRUSTED_CALENDAR_EVENT"
UNTRUSTED_CALENDAR_FENCE_CLOSE = ">>>END_UNTRUSTED_CALENDAR_EVENT"
_CALENDAR_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_CALENDAR_FENCE_OPEN)
_CALENDAR_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_CALENDAR_FENCE_CLOSE)

# Delimiters that wrap the agent's own checklist task texts when the dashboard
# re-states them to a fresh or live session (``_ChatSlot.todo_recovery_prompt``
# / ``todo_sync_prompt``). A task text is whatever the agent typed into its
# todo_list tool, which can have been copied from a file or a page, so it is
# re-sent as data inside this fence, never as an instruction.
UNTRUSTED_TODO_FENCE_OPEN = "<<<UNTRUSTED_TODO_TEXT"
UNTRUSTED_TODO_FENCE_CLOSE = ">>>END_UNTRUSTED_TODO_TEXT"
_TODO_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_TODO_FENCE_OPEN)
_TODO_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_TODO_FENCE_CLOSE)

# Delimiters that wrap a persistent cron job's own previous-run result when the
# next run is given it as dedup context (``cron_service.identity``). That result
# is model output and can quote whatever the previous run read from a tool, a
# ticket or a page, so it is re-sent as data inside this fence.
UNTRUSTED_CRON_RESULT_FENCE_OPEN = "<<<UNTRUSTED_PREVIOUS_RUN_RESULT"
UNTRUSTED_CRON_RESULT_FENCE_CLOSE = ">>>END_UNTRUSTED_PREVIOUS_RUN_RESULT"
_CRON_RESULT_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_CRON_RESULT_FENCE_OPEN)
_CRON_RESULT_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_CRON_RESULT_FENCE_CLOSE)

# Delimiters that wrap a page's content in the ``browser`` tool's ``read`` result
# (``mcp_tools.browser``). The page wrote that text, so it sits inside this fence
# with every untrusted fence neutralized, and the tool's own lines (the header,
# the hand-back line) stay outside it.
UNTRUSTED_BROWSER_PAGE_FENCE_OPEN = "<<<UNTRUSTED_BROWSER_PAGE"
UNTRUSTED_BROWSER_PAGE_FENCE_CLOSE = ">>>END_UNTRUSTED_BROWSER_PAGE"
_BROWSER_PAGE_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_BROWSER_PAGE_FENCE_OPEN)
_BROWSER_PAGE_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_BROWSER_PAGE_FENCE_CLOSE)

# Delimiters that wrap the message a person asked about with a chat channel's
# message command (Discord's "Ask Kiro about this"). Another member, a bot or a
# webhook can have written it, so it is re-sent as data inside this fence.
UNTRUSTED_QUOTED_MESSAGE_FENCE_OPEN = "<<<UNTRUSTED_QUOTED_MESSAGE"
UNTRUSTED_QUOTED_MESSAGE_FENCE_CLOSE = ">>>END_UNTRUSTED_QUOTED_MESSAGE"
_QUOTED_MESSAGE_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_QUOTED_MESSAGE_FENCE_OPEN)
_QUOTED_MESSAGE_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_QUOTED_MESSAGE_FENCE_CLOSE)

# Delimiters that wrap the owner's writing style notes, their example lines and the
# Bot's draft in the rewrite turn behind ``restyle_as_owner``
# (``member_writing_style_turn``). The Bot wrote the draft, so all three are re-sent
# as data inside this fence.
UNTRUSTED_STYLE_DATA_FENCE_OPEN = "<<<UNTRUSTED_STYLE_DATA"
UNTRUSTED_STYLE_DATA_FENCE_CLOSE = ">>>END_UNTRUSTED_STYLE_DATA"
_STYLE_DATA_FENCE_OPEN_RE = _fence_marker_regex(UNTRUSTED_STYLE_DATA_FENCE_OPEN)
_STYLE_DATA_FENCE_CLOSE_RE = _fence_marker_regex(UNTRUSTED_STYLE_DATA_FENCE_CLOSE)

# Delimiters that wrap the origin thread's text in a Slack code channel's first
# turn (``slack.code_channels.routing._seed_context``). Anyone in that thread
# could have written the text. Matched head-anchored on the normalized view (the
# em dash folds to ``-``), like the structural markers below.
SLACK_SEED_FENCE_OPEN = "[SLACK THREAD — UNTRUSTED DATA]"
SLACK_SEED_FENCE_CLOSE = "[END SLACK THREAD]"
_SLACK_SEED_FENCE_OPEN_RE = re.compile(r"\[\s*SLACK\s*THREAD\b", re.IGNORECASE)
_SLACK_SEED_FENCE_CLOSE_RE = re.compile(r"\[\s*END\s*SLACK\s*THREAD", re.IGNORECASE)
# The labels around a joined code channel's record and messages
# (``context_assembly.turn_message``, ``code_channel_text``), matched the same way.
_SLACK_CODE_CHANNEL_OPEN_RE = re.compile(r"\[\s*SLACK\s*CODE\s*CHANNEL\b", re.IGNORECASE)
_SLACK_CODE_CHANNEL_CLOSE_RE = re.compile(r"\[\s*END\s*SLACK\s*CODE\s*CHANNEL", re.IGNORECASE)

_UNTRUSTED_FENCE_RES: tuple[re.Pattern[str], ...] = (
    _SLACK_SEED_FENCE_CLOSE_RE,
    _SLACK_SEED_FENCE_OPEN_RE,
    _SLACK_CODE_CHANNEL_CLOSE_RE,
    _SLACK_CODE_CHANNEL_OPEN_RE,
    _THREAD_FENCE_CLOSE_RE,
    _THREAD_FENCE_OPEN_RE,
    _CALENDAR_FENCE_CLOSE_RE,
    _CALENDAR_FENCE_OPEN_RE,
    _TODO_FENCE_CLOSE_RE,
    _TODO_FENCE_OPEN_RE,
    _CRON_RESULT_FENCE_CLOSE_RE,
    _CRON_RESULT_FENCE_OPEN_RE,
    _BROWSER_PAGE_FENCE_CLOSE_RE,
    _BROWSER_PAGE_FENCE_OPEN_RE,
    _QUOTED_MESSAGE_FENCE_CLOSE_RE,
    _QUOTED_MESSAGE_FENCE_OPEN_RE,
    _STYLE_DATA_FENCE_CLOSE_RE,
    _STYLE_DATA_FENCE_OPEN_RE,
)


def _neutralize_fence_markers(text: str) -> str:
    """Replace Unicode-normalized variants of every untrusted fence in *text*.

    Covers the Slack code-channel seed, thread-parent, calendar-event, todo-text,
    previous-run-result, browser-page, quoted-message and style-data fences, open and
    close. The
    shared marker matcher supplies NFKC, default-ignorable removal, and
    original-coordinate spans; the replacement remains fence-specific. Controls are
    left out of the view too: the MCP reply sanitizer deletes them later, so one
    inside a fence must not hide it here.
    """
    spans = _marker_spans(text, _UNTRUSTED_FENCE_RES, drop_controls=True)
    return _apply_marker_spans(text, spans, _THREAD_FENCE_NEUTRALIZED)


# Primary structural boundary markers that ``build_message`` uses to separate
# TRUSTED framing (the agent system prompt, the critical-rules block, the
# session-context wrapper, the current-user-request header) from the UNTRUSTED
# content concatenated into the SAME single-turn prompt string. Because the
# prompt is delivered as one turn (no first-class role=system/role=user
# channel), these static, public markers are the ONLY boundary the model has.
# Untrusted text mixed into the prompt — memory / lessons / history / episodic /
# channel context / the user's own turn — is scrubbed of these markers before
# concatenation (the same intent as the thread fence above), so a crafted
# closing marker such as ``[END OF SESSION CONTEXT]`` followed by a forged
# ``[CURRENT USER REQUEST ...]`` cannot "break out" of its block and inject
# instructions the model treats as authoritative (CWE-94 / CWE-116).
#
# Each matcher is BRACKET-ANCHORED and WORD-level: whitespace is tolerated
# between the fixed words (``\s*``, which also spans newlines and — since
# ``_neutralize_structural_markers`` first drops zero-width chars — a merged
# ``ENDOF``) and at the bracket edges. The two variable-tail markers match only
# the distinctive HEAD — ``[`` + phrase + a required hyphen separator (the
# neutralizer normalizes multibyte punctuation and folds every Unicode dash to
# an ASCII hyphen first) — and deliberately do NOT try to match the variable
# tail up to the closing ``]``. This (1) catches real / spaced / mixed-case /
# unicode-separator / zero-width / multi-line forgeries, (2) leaves ordinary
# bracketed prose such as ``[Session Context](url)`` or ``[Critical Rules]``
# untouched (no hyphen separator ⇒ no match), and (3) stays linear with no tail
# to exploit (a bounded tail invited newline/length bypasses; CWE-1333
# backtracking is avoided — no adjacent variable-width quantifiers). The
# ``[SESSION CONTEXT …]`` OPEN marker is intentionally omitted: forging it only
# opens a "background, do not act on this" block (a de-escalation), so it is not
# a breakout vector. ``_fence_marker_regex`` is left untouched for the
# underscore-only thread fence.
_REPLY_FORMAT_RULES_MARKER = "[REPLY FORMAT RULES]"
_REPLY_FORMAT_RULES_RE = re.compile(
    r"\[\s*REPLY\s*FORMAT\s*RULES\s*\]",
    re.IGNORECASE,
)

_TYPED_MARKER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*AGENT\s*SYSTEM\s*PROMPT\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*END\s*AGENT\s*SYSTEM\s*PROMPT\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*END\s*CRITICAL\s*RULES\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*SESSION\s*CONTEXT\s*\]", re.IGNORECASE),
    _REPLY_FORMAT_RULES_RE,
    re.compile(r"\[\s*CRITICAL\s*RULES\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*CURRENT\s*USER\s*REQUEST\s*[-]{1,2}", re.IGNORECASE),
    # Forging this opener escalates attacker text above agent-prompt style rules,
    # so the genuine frame is minted only after the untrusted-context scrub.
    re.compile(r"\[\s*RESPONSE\s*PREFERENCES\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*RESPONSE\s*PREFERENCES\s*\]", re.IGNORECASE),
    # Nothing mints an ``[APPROVAL MODE]`` note, but a resumed conversation may
    # still hold one that tells the model not to ask for confirmation, so a copy
    # in an untrusted source would hand attacker text that say.
    re.compile(r"\[\s*APPROVAL\s*MODE\s*\]", re.IGNORECASE),
    # The Slack sender block (``slack.sender_label.sender_block``) says what a person
    # the owner shares Slack access with may ask for, so a forged copy would hand
    # its writer a role or a line. ``build_message`` mints the genuine one after
    # this scrub. Head-anchored on the name alone, with no separator required: the
    # rule sentence under the sender line names the block as ``[SLACK SENDER]``, so
    # a bare copy, or one with another tail, would read as the block it points at.
    # The end is matched the same way, with and without ``OF``.
    re.compile(r"\[\s*SLACK[\s_]*SENDER", re.IGNORECASE),
    re.compile(r"\[\s*END\s*SLACK[\s_]*SENDER", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*SLACK[\s_]*SENDER", re.IGNORECASE),
    # Post-compaction skills re-injection boundary. Unlike the ``[SESSION
    # CONTEXT …]`` OPEN marker (omitted above because forging it only opens a
    # "background, do not act on this" block), forging THIS open marker is an
    # escalation: it presents attacker-chosen text as the platform-supplied
    # skills index — a catalog of capability names and on-disk paths the model
    # is told to read. Head-anchored with the required hyphen separator, per
    # the variable-tail convention above.
    re.compile(r"\[\s*REINJECTED\s*AFTER\s*COMPACTION\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*REINJECTED\s*\]", re.IGNORECASE),
    # Folder steering's own frame. Forging the opener presents attacker text
    # (a channel message, a memory line, a steering BODY) as operator-selected
    # folder rules "to follow as you would project steering" -- an escalation.
    # The genuine section is therefore minted AFTER this scrub, by
    # ``build_message`` (fresh session) and the compaction-reinjection leg,
    # never inside the scrubbed session-context tail. Head-anchored with the
    # required hyphen separator, per the variable-tail convention above.
    re.compile(r"\[\s*FOLDER\s*STEERING\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*FOLDER\s*STEERING\s*\]", re.IGNORECASE),
    # The checklist blocks the runner prepends for a fresh or live session
    # (``_ChatSlot.todo_recovery_prompt`` / ``todo_sync_prompt``). Minted AFTER
    # the egress scrub, like folder steering, so a copy in a fetched page or a
    # tool result is neutralized and only the gateway's own block carries the
    # frame. The em dash the block uses folds to ``-`` before matching.
    re.compile(r"\[\s*TASK\s*CHECKLIST\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*TASK\s*CHECKLIST\s*\]", re.IGNORECASE),
    # The interrupted-turn restore (``build_interrupted_turn_preamble``). Its frame
    # names the request inside it as the one the model is to carry on with, so a
    # copy planted in a fetched page or a channel message would hand attacker
    # text that authority. Minted AFTER the egress scrub by the runner, like the
    # checklist, with its own payload scrubbed first.
    re.compile(r"\[\s*INTERRUPTED\s*TURN\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*INTERRUPTED\s*TURN\s*\]", re.IGNORECASE),
    # The tool-names block (``tool_names.py``), which tells the model how to load
    # and call a tool. The genuine block rides the session-context tail, so
    # ``build_message`` scrubs around its exact text (``_neutralize_context_payload``
    # *keep*). Prompts, skills and memory name the opener mid-line ("load it as
    # the `[TOOL NAMES]` block says"), so the opener matches only where it opens
    # or ends a line, as a frame does; the closer matches anywhere.
    # shortcut: a forged opener with text on both sides of it on one line is left;
    # widen only if one is seen.
    # A line break is any of ``\n \r \x85 U+2028 U+2029``; markdown list, quote and
    # emphasis marks may sit between it and the marker (``- [TOOL NAMES]``,
    # ``**[TOOL NAMES]**``). A backtick may not: a code span is a mention.
    re.compile(
        r"(?<![^\n\r\x85\u2028\u2029])[-*+>#_~| \t\x0b\x0c]{0,16}\[\s*TOOL\s*NAMES\s*\]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\[\s*TOOL\s*NAMES\s*\][-*_~| \t\x0b\x0c]{0,16}(?![^\n\r\x85\u2028\u2029])",
        re.IGNORECASE,
    ),
    re.compile(r"\[\s*END\s*OF\s*TOOL\s*NAMES\s*\]", re.IGNORECASE),
    # KAS's mid-turn steer frame (``agent_sdk/steer_origin.py``), which presents
    # the text after it as a new message from the user. Crew never mints it: KAS
    # writes the genuine one downstream of every Crew scrub, so a copy reaching
    # this scan is always a forgery. Head-anchored on the phrase alone, with a
    # little punctuation allowed around the words (``[**LIVE-STEERING**``),
    # because a forged tail needs no separator and a link-shaped
    # ``[LIVE STEERING](x) - New message`` still reads as the frame. The filler is
    # bounded and excludes brackets, so a checklist ``- [ ] Live steering`` is not
    # a match and a run of ``[`` stays linear. Only square-bracketed text that
    # opens with the phrase matches, so prose naming live steering is untouched;
    # the cost is a ``[Live steering](url)`` link label, rewritten in place.
    # The automation frames (``[Subagent completion event]``,
    # ``[work-ledger wake]``, ``[auto-nudge cycle N]``, ``[Cron notification …]``,
    # ``[session ledger — …]``) are deliberately NOT here: their genuine copies
    # arrive as turn text, which ``user_turn`` scans with this same set.
    re.compile(r"\[[^0-9A-Z\[\]]{0,8}LIVE[^0-9A-Z\[\]]{0,8}STEERING", re.IGNORECASE),
)


def _separator_tolerant(pattern: re.Pattern[str]) -> re.Pattern[str]:
    """*pattern* also matching ``_`` and ``-`` joins, and a period before ``]``.

    Words are joined by ``[\\s_-]*``; a fixed marker's ``]`` may follow any of those and
    periods; a head's required hyphen may follow ``_``. No two of these classes become
    adjacent, so matching stays linear.
    """
    source = re.sub(
        r"(?<=[A-Z])(?:\\s\*|\[\\s_\]\*)(?=[A-Z])", lambda _: r"[\s_-]*", pattern.pattern
    )
    source = re.sub(r"(?<=[A-Z])\\s\*\\\]", lambda _: r"[\s_.-]*\]", source)
    source = re.sub(r"(?<=[A-Z])\\s\*\[-\]", lambda _: r"[\s_]*[-]", source)
    return re.compile(source, pattern.flags)


# What text other people and tools wrote is scrubbed with. The words a turn sends as its
# request keep ``_TYPED_MARKER_RES``: there brackets also hold code, such as
# ``cfg[approval_mode]`` or a ``[tool_names]`` INI section, which must arrive as typed.
_STRUCTURAL_MARKER_RES: tuple[re.Pattern[str], ...] = tuple(
    _separator_tolerant(pattern) for pattern in _TYPED_MARKER_RES
)
_STRUCTURAL_MARKER_NEUTRALIZED = "[marker-removed]"

# Unicode Default_Ignorable_Code_Point includes more than category Cf. Marker
# matching removes these code points from its VIEW only (the original text is
# unchanged unless the surrounding marker matches), closing invisible-split
# variants such as U+034F and variation selectors without mutating prose.
_MARKER_IGNORABLE_RANGES: tuple[tuple[int, int], ...] = (
    (0x034F, 0x034F),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x2065, 0x2065),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _is_marker_ignorable(ch: str) -> bool:
    if unicodedata.category(ch) == "Cf":
        return True
    codepoint = ord(ch)
    return any(start <= codepoint <= end for start, end in _MARKER_IGNORABLE_RANGES)


# Forgeable member-authority markers, scrubbed from every VARIABLE payload the
# member section frames (description, triggers, rules, briefing). The genuine
# headers are minted by ``_build_member_section``'s own f-strings AFTER this
# scrub, so a forged ``[PERMANENT RULES — …]`` planted in the agent-writable
# briefing (steered external content) cannot render as the user-owned layer.
# Deliberately NOT added to ``_STRUCTURAL_MARKER_RES``: that scan runs over the
# whole session-context tail, which CONTAINS the genuine member section, so a
# global pattern would neutralize the real header along with the forgery —
# content-time scrubbing is the only placement that distinguishes them.
# Head-anchored with the required separator, per the variable-tail convention
# on ``_STRUCTURAL_MARKER_RES``.
_MEMBER_MARKER_RES: tuple[re.Pattern[str], ...] = (
    # Every minted header in BOTH shapes: the exact closing-bracket form and
    # the hyphen-tail form (`[HOW YOU WORK — override]`), since a forged
    # variant of either still reads authoritative to the model. The scrub runs
    # on a normalized view (dashes folded to '-'), so one hyphen class covers
    # every Unicode dash.
    re.compile(r"\[\s*MEMBER\s*IDENTITY\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*MEMBER\s*IDENTITY\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*END\s*MEMBER\s*IDENTITY\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*END\s*MEMBER\s*IDENTITY\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*HOW\s*YOU\s*WORK\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*HOW\s*YOU\s*WORK\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*PERMANENT\s*RULES\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*PERMANENT\s*RULES\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*CURRENT\s*ASSIGNMENT\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*CURRENT\s*ASSIGNMENT\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*GOALS\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*GOALS\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*SOUL\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*SOUL\s*\]", re.IGNORECASE),
    # The Focus header is YOUR FOCUS, so a bare [focus] in an owner's text is left alone.
    re.compile(r"\[\s*YOUR\s*FOCUS\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*FOCUS\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*CREW\s*MEMBER\s*OPERATING\s*MODE\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*CREW\s*MEMBER\s*OPERATING\s*MODE\s*[-]{1,2}", re.IGNORECASE),
    re.compile(r"\[\s*YOUR\s*CREW\s*LOG\b", re.IGNORECASE),
)


def _member_normalized_view(text: str) -> str:
    """The member scrub's historical whole-string normalization.

    NFKC-fold (fullwidth/compatibility confusables like
    ``［ＰＥＲＭＡＮＥＮＴ ＲＵＬＥＳ］`` collapse to their ASCII forms), then
    drop Unicode default-ignorables, fold ``_MULTIBYTE_TABLE`` punctuation,
    and map every Unicode dash (``Pd``) to ASCII ``-``. NFKC runs first
    because it maps compatibility glyphs the category filters never touch;
    the ignorable/dash passes stay because NFKC preserves grapheme joiners,
    variation selectors, and most dashes. Kept as the fail-closed floor for
    :func:`_scrub_member_payload`.

    Every pass leaves an ASCII character as it is (no ASCII character is
    ignorable, none is in ``_MULTIBYTE_TABLE``, and ``-`` is the only ASCII
    ``Pd``), so only the non-ASCII characters of the NFKC form are folded. The
    fold of a character does not depend on its neighbours, so each distinct
    one is folded once and its reading is reused at every later position.
    """
    if text.isascii():
        return text
    folds: dict[str, str] = {}

    def fold(match: re.Match[str]) -> str:
        char = match.group()
        if char not in folds:
            folds[char] = _member_view_fold(match)
        return folds[char]

    return _VIEW_SPECIAL_RE.sub(fold, unicodedata.normalize("NFKC", text))


def _member_view_fold(match: re.Match[str]) -> str:
    """One non-ASCII character of the NFKC form, as :func:`_member_normalized_view` reads it."""
    ch = match.group()
    if _is_marker_ignorable(ch):
        return ""
    return "".join(
        "-" if unicodedata.category(folded) == "Pd" else folded
        for folded in ch.translate(_MULTIBYTE_TABLE)
    )


def _member_view_without_marks_is_clean(text: str) -> bool:
    """Whether *text* holds no combining mark and no member marker as the span scan reads it.

    The span scan (``_member_marker_spans``) reads a base character together
    with its combining marks. In text without a mark every such sequence is one
    character, so the scan's view is *text* with each non-ASCII character
    replaced by the normalized view of that character alone. That is one
    translated copy, and when no marker pattern matches it the scan has no span
    to return. Text that holds a mark, or whose copy matches a pattern, answers
    False and is left to the scan. A mark is looked for before any character is
    folded, so text that holds one costs at most one category call for each of
    its distinct non-ASCII characters here.
    """
    outside = [char for char in set(text) if not char.isascii()]
    if any(unicodedata.category(char).startswith("M") for char in outside):
        return False
    view = text.translate(
        {
            ord(char): _VIEW_SPECIAL_RE.sub(_member_view_fold, unicodedata.normalize("NFKC", char))
            for char in outside
        }
    )
    return not any(pattern.search(view) for pattern in _MEMBER_MARKER_RES)


def _scrub_member_payload(text: str) -> str:
    """Neutralize member-authority markers in an untrusted payload.

    Detection runs on a normalized view (NFKC + ignorable drop + ``Pd`` fold, see
    :func:`_member_marker_spans`) so a confusable forgery
    (``[PERM<zwsp>ANENT RULES‐``) cannot slip past the ASCII patterns — but
    the rewrite is SPAN-LOCAL in the ORIGINAL text: only matched marker spans
    are replaced, so legitimate fullwidth/compatibility characters, zero-width
    joiners and Unicode dashes outside a forgery survive byte-exact. A
    permanent rule protecting ``Ａ.txt`` reaches the member naming ``Ａ.txt``,
    not its NFKC fold (the whole-payload normalized injection this replaces
    handed the member a subtly different safety boundary than the user wrote).

    FAIL-CLOSED FLOOR: the span-scrubbed result is re-checked against the
    historical whole-string normalized view; if any marker pattern still
    matches there, the scrub degrades to exactly that historical behavior —
    normalize the whole payload and substitute every match. A mapping defect
    can therefore cost fidelity, never admit a forgery: every return value
    either passes the whole-string detector clean or IS its output.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    scrubbed = text
    if text.isascii() or not _member_view_without_marks_is_clean(text):
        scrubbed = _apply_marker_spans(text, ctx._member_marker_spans(text))
    residue = _member_normalized_view(scrubbed)
    if any(pattern.search(residue) for pattern in _MEMBER_MARKER_RES):
        for pattern in _MEMBER_MARKER_RES:
            residue = pattern.sub(_STRUCTURAL_MARKER_NEUTRALIZED, residue)
        return residue
    return scrubbed


# The frame ``dashboard.chat_turn.turn_context`` mints around each queued
# background-context entry: ``[Background context from "<source>"]`` ...
# ``[End of background context]``. Not in ``_STRUCTURAL_MARKER_RES``, for the
# member-marker reason above: the frames ride the user turn, which that scrub
# covers, so it would remove the genuine frame too. Each entry's content is
# scrubbed of these instead, before its frame is minted.
_BACKGROUND_CONTEXT_FRAME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*BACKGROUND\s*CONTEXT\s*FROM\b", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*BACKGROUND\s*CONTEXT\b", re.IGNORECASE),
)


def neutralize_background_context_frame(text: str) -> str:
    """*text* with every look-alike background-context frame line neutralized."""
    return _apply_marker_spans(text, _marker_spans(text, _BACKGROUND_CONTEXT_FRAME_RES))


# The sender tag ``shared_crew.attribution.sender_line`` puts on its own line before
# a dashboard message: ``[from: <name> (<login>)]``. Not in ``_STRUCTURAL_MARKER_RES``,
# for the member-marker reason: the genuine tag rides the user turn that scrub
# covers. On a Crew others can write in, the text people wrote is scrubbed of it
# instead (``turn.user_turn`` from the user's range on, ``prompt_assembly`` on the
# replayed text put before it), so only the tag Crew stamps reads as one. Matched
# where a line opens, after markdown list, quote or emphasis marks, as the genuine
# tag stands; ``see the [from: x] note`` mid-line is prose. The marks before it are
# unbounded, so no run of spaces hides it, and the scan stays linear: only a line
# start can begin a match and the mark class holds no line break or ``[``.
# shortcut: a look-alike after other text on the same line is left, since it does
# not stand where the genuine tag does; widen only if one is seen.
_SENDER_TAG_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![^\n\r\x85\u2028\u2029])[-*+>#_~| \t\x0b\x0c]*\[\s*FROM\s*:",
        re.IGNORECASE,
    ),
)


#: Every line boundary ``str.splitlines`` knows, as ``\n``: one character for one,
#: so offsets into the copy are offsets into the original.
_LINE_BOUNDARIES_AS_NEWLINE = str.maketrans(
    dict.fromkeys("\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029", "\n")
)


def sender_tag_spans(text: str) -> list[tuple[int, int]]:
    """Spans of every look-alike sender tag in *text*, in original coordinates.

    Read on a copy whose line boundaries are all ``\\n`` and with controls left out
    of the view, so a control can neither hide the tag nor, as a line break the
    view drops, move it off a line start.
    """
    return _marker_spans(
        text.translate(_LINE_BOUNDARIES_AS_NEWLINE), _SENDER_TAG_RES, drop_controls=True
    )


def neutralize_sender_tag(text: str) -> str:
    """*text* with every look-alike ``[from: ...]`` sender tag neutralized."""
    return _apply_marker_spans(text, sender_tag_spans(text))


#: The ``Role: `` label a session replay puts before each row (``replay.replay_text``).
_REPLAY_ROLE_LABEL_RE = re.compile(r"^[A-Z][a-z]*: ?", re.MULTILINE)


def neutralize_replay_sender_tag(text: str) -> str:
    """*text*, a session replay of ``Role: content`` rows, with every look-alike tag neutralized.

    Each row's label reads as line breaks in a same-length view, so a tag on a
    row's first line stands at a line start, and only the tag is rewritten: the
    label stays. A ``Word: `` line inside a row reads the same way, which only
    widens what is rewritten.
    """
    view = _REPLAY_ROLE_LABEL_RE.sub(lambda m: "\n" * len(m.group()), text)
    return _apply_marker_spans(text, sender_tag_spans(view))


# The fence ``dashboard.mate_user_actions.terminal_line`` mints around a command the
# user ran from a crewmate's card or code block. Only the closer is scrubbed: a copy
# of the opener inside the fence is data, and ``<<< command`` is a bash here-string.
# shortcut: ``>>end of command`` (two ``>``) and reworded closers are left; neither
# is the minted closer. Widen only if one is seen.
_USER_ACTION_COMMAND_CLOSE_RE = _fence_marker_regex(">>>END_OF_COMMAND")


def neutralize_user_action_command_close(text: str) -> str:
    """*text* with every look-alike ``>>>end of command`` closer neutralized."""
    spans = _marker_spans(text, (_USER_ACTION_COMMAND_CLOSE_RE,), drop_controls=True)
    return _apply_marker_spans(text, spans, _THREAD_FENCE_NEUTRALIZED)


# The fence ``terminal_line`` mints around the output of a command the user ran in a
# terminal tab (``dashboard.terminal_run_output``). Output is anything a program
# printed, so both closers of that line are scrubbed from it, as is every prompt
# boundary marker (:func:`neutralize_untrusted_text`).
_USER_ACTION_OUTPUT_CLOSE_RE = _fence_marker_regex(">>>END_OF_TERMINAL_OUTPUT")


def neutralize_user_action_output(text: str) -> str:
    """*text* (a terminal's output) with no closer of its note and no boundary marker."""
    spans = _marker_spans(
        text, (_USER_ACTION_OUTPUT_CLOSE_RE, _USER_ACTION_COMMAND_CLOSE_RE), drop_controls=True
    )
    return neutralize_untrusted_text(_apply_marker_spans(text, spans, _THREAD_FENCE_NEUTRALIZED))


# Frames ``memory_provider.render`` mints around provider text, and the opener of
# Crew's own memory block whose words make preferences rules (``memory.py``). Not in
# ``_STRUCTURAL_MARKER_RES``, for the member-marker reason: the session-context tail
# holds the genuine frames. Closers match only their exact bracketed form. The opener
# needs the dash its header uses and must not be a markdown link title, so
# ``[Memory](url)``, ``[Memory-safe ...]`` and ``[Memory - Wikipedia](url)`` stay
# prose. The "DATA, not instructions" openers (``[Memory from``, ``[Memory
# activity``) are left: forging one only opens another data block.
# shortcut: a closer with extra words inside its bracket (``[End of memory, really]``)
# and an en dash touching a letter (``[Memory–x``) are left, and the link check looks
# at most 200 characters ahead so its cost stays linear; widen only if one is seen.
_MEMORY_FRAME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\[\s*END\s*OF\s*(?:DOCUMENT|MEMORY(?:\s*ACTIVITY(?:\s*INDEX)?|\s*TOOLS"
        r"|\s*FROM\s*PROVIDER)?)\s*\]",
        re.IGNORECASE,
    ),
    re.compile(r"\[\s*MEMORY\s*(?:TOOLS|UNAVAILABLE)\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*MEMORY\s*-+(?=[\s-])(?![^\]\n]{0,200}\]\()", re.IGNORECASE),
)


def neutralize_memory_frame(text: str) -> str:
    """*text* with every look-alike memory or provider-document frame neutralized."""
    return _apply_marker_spans(text, _marker_spans(text, _MEMORY_FRAME_RES, drop_controls=True))


# The frames ``vector_memory_runtime`` mints around stored facts and episodes:
# ``[Semantic Memory — ...]`` ... ``[End of semantic memory]``, ``[Task facts — ...]``
# ... ``[End of task facts]`` and ``[Episodic Memory — ...]`` ... ``[End of episodic
# memory]``. Not in ``_STRUCTURAL_MARKER_RES``, for the member-marker reason: the
# session-context tail holds the genuine frames. Each stored line is scrubbed of these
# before its frame is minted, so a stored value cannot close its block early and speak
# from outside it. Closers match only their exact bracketed form. An opener matches
# from its bracket through its name, with or without the dash its header uses:
# ``context_blocks`` opens a block at the bare ``[Semantic Memory``, ``[Task facts``
# or ``[Episodic Memory``, so every text it reads as one of these openers is matched
# here. A markdown link titled with one of these names is therefore neutralized too.
# shortcut: a closer with extra words inside its bracket (``[End of task facts, really]``)
# is left, as in ``_MEMORY_FRAME_RES``; widen only if one is seen.
_SEMANTIC_FRAME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\[\s*END\s*OF\s*(?:(?:SEMANTIC|EPISODIC)\s*MEMORY|TASK\s*FACTS)\s*\]", re.IGNORECASE
    ),
    re.compile(r"\[\s*(?:(?:SEMANTIC|EPISODIC)\s*MEMORY|TASK\s*FACTS)", re.IGNORECASE),
)
# The stored lines sit inside Crew's own memory block (``memory.py``), so they are
# scrubbed of that block's frames in the same pass.
_STORED_MEMORY_FRAME_RES: tuple[re.Pattern[str], ...] = (*_MEMORY_FRAME_RES, *_SEMANTIC_FRAME_RES)


def neutralize_semantic_frame(text: str) -> str:
    """*text* with every look-alike semantic, task-facts, episodic or memory frame neutralized."""
    return _apply_marker_spans(
        text, _marker_spans(text, _STORED_MEMORY_FRAME_RES, drop_controls=True)
    )


# The closer of the wrapper a cron delivery is framed in
# (``state_parts.injected_turns``: ``[Cron notification from "<job>"]`` ...
# ``[End of cron notification]``). A cron's message and its job name are job-authored,
# so a copy of the closer in either would end the frame early and the text after it
# would read as outside the notification. Only the exact bracketed closer matches;
# the opener is matched by the drain at the start of the turn text only, so a copy
# inside the body is left as written.
_CRON_NOTIFY_CLOSER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*END\s*OF\s*CRON\s*NOTIFICATION\s*\]", re.IGNORECASE),
)


def neutralize_cron_notify_closer(text: str) -> str:
    """*text* with every look-alike ``[End of cron notification]`` closer neutralized."""
    return _apply_marker_spans(
        text, _marker_spans(text, _CRON_NOTIFY_CLOSER_RES, drop_controls=True)
    )


def cron_notify_label(name: str) -> str:
    """A cron job's *name* as the wrapper's one-line label, closer neutralized."""
    return neutralize_cron_notify_closer(" ".join(name.split()))


# The frame ``pinned_memory.render`` mints around a session's pinned memory:
# ``[Kiro Crew pinned memory]`` ... ``[End of pinned memory]``. Not in
# ``_STRUCTURAL_MARKER_RES``, for the member-marker reason: the post-compaction block
# holds the genuine frame. Each entry's text is scrubbed of these before the frame is
# minted, so an entry cannot close the block early and speak from outside it.
_PINNED_MEMORY_FRAME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*KIRO\s*CREW\s*PINNED\s*MEMORY\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*PINNED\s*MEMORY\s*\]", re.IGNORECASE),
)


def neutralize_pinned_memory_frame(text: str) -> str:
    """*text* with every look-alike pinned-memory frame neutralized."""
    return _apply_marker_spans(
        text, _marker_spans(text, _PINNED_MEMORY_FRAME_RES, drop_controls=True)
    )


# The closers of the frames ``messaging.attachments`` mints around a file a person
# forwards: ``[End of file]``, ``[End of document]`` and ``[End of attached file]``.
# Not in ``_STRUCTURAL_MARKER_RES``, for the member-marker reason: the genuine frames
# ride the user turn. A file's shown text, name and declared type are scrubbed of these
# before the frame is minted, so a file cannot end its frame early and read as the
# sender's words. The openers are left: forging one only nests another frame inside it.
_ATTACHMENT_FRAME_CLOSER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*END\s*OF\s*(?:(?:ATTACHED\s*)?FILE|DOCUMENT)\s*\]", re.IGNORECASE),
)


def neutralize_attachment_frame(text: str) -> str:
    """*text* with every look-alike attachment frame closer neutralized."""
    return _apply_marker_spans(
        text, _marker_spans(text, _ATTACHMENT_FRAME_CLOSER_RES, drop_controls=True)
    )


# The frame the webhook intake (``dashboard.handlers.hooks_webhook_intake``) mints
# around a hook's saved context: ``=== Restored Context (from prior session) ===``
# ... ``=== End Restored Context ===``. Not in ``_STRUCTURAL_MARKER_RES``, for the
# member-marker reason above: the genuine frame rides the user turn, which that
# scrub covers. The webhook payload and the saved context are scrubbed of it
# instead, before the frame is minted. Two shapes: the phrase anywhere, with any
# run of spaces, line breaks, symbols or invisible characters between its two
# words but no sentence punctuation (``Service restored. Context: ...`` is
# prose, not a banner); and the leading ``==`` run of every line that opens with
# one, unless the line is a known-plain shape (see :func:`_banner_line_is_plain`).
# ``===`` inside a line (``a === b``) is left alone. When the body may name the
# frame (:func:`_body_may_name_frame`) no line is plain and the phrase also
# matches across punctuation: exactly the scrub before the plain shapes existed,
# so a banner split over lines (``===\nEnd Restored. Context\n===``) is cut.
_RESTORED_CONTEXT_PHRASE_RE = re.compile(r"RESTORED(?:_|[^\w.,;:!?])*CONTEXT", re.IGNORECASE)
_RESTORED_CONTEXT_ANY_PHRASE_RE = re.compile(r"RESTORED[\W_]*CONTEXT", re.IGNORECASE)
# Digits and symbols that stand in for a frame word's letters (``R3st0red``).
_FRAME_WORD_LEET = str.maketrans("03457@$", "oeastas")
# A non-ASCII character touching an ASCII letter: a look-alike inside a word
# (``Сontext`` with a Cyrillic initial, ``®estored``).
_MIXED_SCRIPT_WORD_RE = re.compile(r"[A-Za-z][^\x00-\x7f]|[^\x00-\x7f][A-Za-z]")
# Scripts whose letters pass for Latin ones (``СОΝТЕХТ`` in Cyrillic and Greek).
_LOOKALIKE_SCRIPT_RE = re.compile(r"[\u0370-\u03ff\u0400-\u052f\u0530-\u058f\u13a0-\u13ff]")
# The NFKC-stable letters in those ranges that Unicode's confusables data (UTS #39,
# 18.0.0) maps to one ASCII letter, each mapped to that letter (line for line below),
# so ``_marker_spans`` also reads a look-alike spelling of a marker as its Latin form.
# Capital iota and its two Cyrillic twins map to ``I`` rather than the data's
# prototype ``l``: the markers are written in capitals.
_LOOKALIKE_LATIN_TABLE = str.maketrans(
    "\u037f\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1"  # Greek and Coptic
    "\u03a4\u03a5\u03a7\u03b1\u03b3\u03b9\u03bd\u03bf\u03c1\u03c3\u03c5\u03dc"
    "\u03ed\u03f3\u03f8\u03fa"
    "\u0405\u0406\u0408\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421"  # Cyrillic
    "\u0422\u0423\u0425\u042c\u0430\u0433\u0435\u043e\u0440\u0441\u0443\u0445"
    "\u0448\u0455\u0456\u0458\u0461\u0474\u0475\u04ae\u04af\u04ba\u04bb\u04bd"
    "\u04c0\u04cf\u0501\u050c\u051a\u051b\u051c\u051d"
    "\u054d\u054f\u0555\u0561\u0563\u0566\u0570\u0575\u0578\u057c\u057d\u0581"  # Armenian
    "\u0582\u0584\u0585"
    "\u13a0\u13a1\u13a2\u13a5\u13a9\u13aa\u13ab\u13ac\u13b3\u13b7\u13bb\u13bd"  # Cherokee
    "\u13c0\u13c2\u13c3\u13cf\u13d2\u13d4\u13d5\u13d9\u13da\u13de\u13df\u13e2"
    "\u13e6\u13e7\u13f3\u13f4",
    "JABEZHIKMNOP"  # Greek and Coptic
    "TYXayivopouF"
    "ojpM"
    "SIJABEKMHOPC"  # Cyrillic
    "TYXbareopcyx"
    "wsijwVvYyhhe"
    "IldGQqWw"
    "USOwqqhjnnug"  # Armenian
    "ifo"
    "DRTiYAJEWMHY"  # Cherokee
    "GhZbRWSVSLCP"
    "KdGB",
)
# A frame-word stem where one symbol may stand in for any letter (``R*st*red``).
_SYMBOL_STEM_RE = re.compile(r"r[a-z\W_]st[a-z\W_]r|c[a-z\W_]nt[a-z\W_]xt")
# A banner opens a line, or follows a separator other than ``\n`` inside one.
_BANNER_OPEN_RE = re.compile(
    r"(?:^|(?<=[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]))"
    r"[^\w\n\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]*={2,}"
)
_BANNER_ARROW_RE = re.compile(r"[^\w\n=]*={2,}>")  # disjoint classes: linear
# What disqualifies a ``==>`` log arrow: a digit or symbol inside a word
# (``R3st0red``), or either frame word once only letters are kept (``R e s t o
# r e d``); a frame word may continue on the next line.
_ARROW_SPLIT_WORD_RE = re.compile(r"[A-Za-z][^A-Za-z\s]+[A-Za-z]")
_ARROW_FRAME_WORD_RE = re.compile(r"RESTOR|CONTEXT", re.IGNORECASE)
# Separators other than ``\n`` that a reader may still show inside one line:
# a banner line holding one is never plain (``===\x0cEnd R3st0red ...``).
_INLINE_BREAK_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]")
# The words of a pytest run banner (``===== 3 failed, 10 passed in 2.1s =====``,
# ``==== short test summary info ====``); ``s`` is the seconds unit.
_TEST_RUN_BANNER_WORDS = frozenset(
    {
        "deselected",
        "durations",
        "error",
        "errors",
        "failed",
        "failures",
        "in",
        "info",
        "no",
        "passed",
        "ran",
        "passes",
        "rerun",
        "s",
        "session",
        "short",
        "skipped",
        "slowest",
        "starts",
        "summary",
        "test",
        "tests",
        "warning",
        "warnings",
        "xfailed",
        "xpassed",
    }
)


def _banner_line_is_plain(line: str) -> bool:
    """Whether a ``==``-opening *line* alone is a shape that cannot pass for the frame.

    Fails closed: a banner line keeps its opening only when it is positively
    known, never by guessing whether its words resemble the frame (look-alike
    letters, misspellings, synonyms and reordering defeat any such guess). After
    NFKC with invisible characters dropped, the line must be ASCII and either
    a ``==>`` log arrow (``==> Building image``) with no ``=`` after the arrow,
    no digit or symbol inside a word and neither frame word, or
    carry no words outside the pytest run-banner words: which covers setext
    underlines and merge-conflict markers (no words at all) and ``===== 3
    failed, 10 passed in 2.1s =====``. Any other ``==`` banner (``=== RUN
    TestX``, ``== Notes ==``) loses its leading run, and so does a line holding
    a control character or a line separator other than ``\n``.
    shortcut: an arrow line with misspelled frame words (``==> End Restoored
    Contxt``) keeps its ``==``; drop the arrow carve-out if that is ever seen.
    """
    line = line.removesuffix("\n").removesuffix("\r")
    if _INLINE_BREAK_RE.search(line):
        return False
    if not line.isascii():
        line = "".join(
            ch for ch in unicodedata.normalize("NFKC", line) if not _is_marker_ignorable(ch)
        )
        if not line.isascii():
            return False
    arrow = _BANNER_ARROW_RE.match(line)
    if arrow:
        rest = line[arrow.end() :]
        return not (
            "=" in rest
            or _ARROW_SPLIT_WORD_RE.search(rest)
            or _ARROW_FRAME_WORD_RE.search(re.sub(r"[^A-Za-z]+", "", rest))
        )
    return all(word in _TEST_RUN_BANNER_WORDS for word in re.findall(r"[a-z]+", line.lower()))


def _body_may_name_frame(text: str) -> bool:
    """Whether *text* anywhere may spell a frame word, so no banner line is plain.

    Judged on the whole body, not line by line, because a banner can be split
    over lines (``===`` / ``End Restored Context`` / ``===``) and blank lines
    can sit between the parts. After NFKC with invisible characters dropped, it
    trips on a non-ASCII character touching an ASCII letter, or on ``RESTOR`` or
    ``CONTEXT`` once stand-in digits are read as letters and everything but
    letters is dropped (``R e s t o r e d``, ``R3st0red``). Over-matching only
    costs ordinary ``==`` lines their opening, as before the plain shapes.
    shortcut: a split banner whose words are misspelled past both stems
    (``Rstord Cntxt``) keeps its wordless ``==`` lines, like the arrow shortcut.
    """
    if not text.isascii():
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", text) if not _is_marker_ignorable(ch)
        )
        if _MIXED_SCRIPT_WORD_RE.search(text) or _LOOKALIKE_SCRIPT_RE.search(text):
            return True
    lowered = text.lower().translate(_FRAME_WORD_LEET)
    if _SYMBOL_STEM_RE.search(re.sub(r"\s+", "", lowered)):
        return True
    letters = re.sub(r"[^a-z]+", "", lowered)
    return _ARROW_FRAME_WORD_RE.search(letters) is not None


def _is_bare_banner(line: str) -> bool:
    """Whether a plain ``==`` *line* has under two words after NFKC (``===``, ``=== 1 ===``)."""
    return len(re.findall(r"[^\W\d_]+", unicodedata.normalize("NFKC", line))) < 2


def neutralize_restored_context_frame(text: str) -> str:
    """*text* with every look-alike restored-context frame neutralized."""
    guarded = _body_may_name_frame(text)
    spans: list[tuple[int, int]] = []
    plain: list[tuple[list[tuple[int, int]], bool]] = []
    offset = 0
    # Split on ``\n`` only: other separators stay inside the line they break,
    # so the plain-shape test judges the whole line a reader sees.
    for line in text.split("\n"):
        # Every banner holds ``=`` (NFKC folds the wide forms to it).
        if "=" in line or not line.isascii():
            opening = [(offset + s, offset + e) for s, e in _marker_spans(line, (_BANNER_OPEN_RE,))]
            if opening and (guarded or not _banner_line_is_plain(line)):
                spans.extend(opening)
            elif opening and (_is_bare_banner(line) or not _BANNER_ARROW_RE.match(line)):
                plain.append((opening, _is_bare_banner(line)))
        offset += len(line) + 1
    # A bare ``===`` line next to another plain banner can frame a title between
    # them whatever its words (``===`` / ``End Restord Contxt`` / ``===``, blank
    # lines or not), so then none of them is plain. One heading underline, one
    # conflict marker, or pytest banners with words only, stay plain.
    # shortcut: two worded pytest banners around misspelled frame words keep
    # their openings; drop the pytest carve-out if that is ever seen.
    if len(plain) > 1 and any(bare for _, bare in plain):
        spans.extend(span for opening, _ in plain for span in opening)
    phrase = _RESTORED_CONTEXT_ANY_PHRASE_RE if guarded and spans else _RESTORED_CONTEXT_PHRASE_RE
    spans.extend(_marker_spans(text, (phrase,)))
    return _apply_marker_spans(text, _merge_overlapping_spans(spans))


def _merge_overlapping_spans(raw: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort and merge overlapping/adjacent match spans (shared by both views)."""
    if not raw:
        return []
    raw.sort()
    merged: list[tuple[int, int]] = []
    for s, e in raw:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


# Characters ``_marker_spans`` sends through the per-character view pipeline:
# non-ASCII, and with ``drop_controls`` also C0/C1 controls other than \t \n \r.
_VIEW_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_VIEW_SPECIAL_RE = re.compile(r"[^\x00-\x7f]")
_VIEW_SPECIAL_OR_CONTROL_RE = re.compile(r"[^\t\n\r\x20-\x7e]")


def _marker_spans(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
    *,
    drop_controls: bool = False,
) -> list[tuple[int, int]]:
    """Merged *patterns* matches in *text*, in original coordinates.

    Matching runs against a normalized view (fold ``_MULTIBYTE_TABLE``
    punctuation, drop format/zero-width chars, and map Unicode dashes to
    ASCII), and again against that view with ``_LOOKALIKE_LATIN_TABLE``
    letters read as Latin, with an index map back to the original offsets.
    Callers can enforce one boundary class without rewriting unrelated trusted
    markers.
    *drop_controls* also leaves C0/C1 control characters other than tab, line
    feed and carriage return, and lone surrogates, out of the view, so one inside
    a marker cannot hide it; these are what the MCP reply sanitizer deletes. A
    prompt keeps them, and a pattern can read one as a boundary (NEXT LINE as a
    line break, a form feed between words), so text that holds one is also
    matched on the default view and, when it holds NEXT LINE, on the dropping
    view with NEXT LINE read as a line feed (one character for one, so the
    offsets hold). Every match set counts.
    """
    special = _VIEW_SPECIAL_RE
    kept: list[tuple[int, int]] = []
    if drop_controls and _VIEW_CONTROL_RE.search(text):
        special = _VIEW_SPECIAL_OR_CONTROL_RE
        kept = _marker_spans(text, patterns)
        if "\x85" in text:
            kept += _marker_spans(text.replace("\x85", "\n"), patterns, drop_controls=True)
    if special is _VIEW_SPECIAL_RE and text.isascii():
        # pure ASCII cannot contain confusables — match directly
        raw = [m.span() for pattern in patterns for m in pattern.finditer(text)]
    elif special is _VIEW_SPECIAL_RE:
        # No control character is dropped from this view, so what a non-ASCII
        # character reads as does not depend on its neighbours: each distinct
        # one is folded once, where it first appears, and its reading is
        # reused at every later position, however much of a large prompt is
        # non-ASCII. Runs of ASCII are copied as they are.
        readings: dict[str, str] = {}

        def read(match: re.Match[str]) -> str:
            char = match.group()
            if char not in readings:
                readings[char] = (
                    ""
                    if drop_controls and unicodedata.category(char) == "Cs"
                    else _VIEW_SPECIAL_RE.sub(
                        _member_view_fold, unicodedata.normalize("NFKC", char)
                    )
                )
            return readings[char]

        norm_str = _VIEW_SPECIAL_RE.sub(read, text)
        lookalike = any(
            ord(candidate) in _LOOKALIKE_LATIN_TABLE
            for reading in readings.values()
            for candidate in reading
        )
        views = (norm_str, norm_str.translate(_LOOKALIKE_LATIN_TABLE)) if lookalike else (norm_str,)
        found = [m.span() for view in views for pattern in patterns for m in pattern.finditer(view)]
        raw = []
        if found:
            # View character i came from original index ``came_from[i]``; the
            # map is built only for a text in which a pattern matched.
            came_from: list[int] = []
            cursor = 0
            for match in special.finditer(text):
                idx = match.start()
                came_from.extend(range(cursor, idx))
                came_from.extend([idx] * len(readings[match.group()]))
                cursor = idx + 1
            came_from.extend(range(cursor, len(text)))
            # Through the last matched char, in original coordinates.
            raw = [(came_from[start], came_from[end - 1] + 1) for start, end in found]
    else:
        # Compatibility-normalized matching view + origin map (normalized char
        # i came from original index ``origin[i]``). NFKC folds fullwidth and
        # other compatibility glyphs; default-ignorables are removed from the
        # view only, so original prose stays byte-identical unless a marker
        # actually matches.
        norm: list[str] = []
        origin: list[int] = []
        cursor = 0
        lookalike = False
        # ASCII is unchanged by every normalization below. Copy entire runs in
        # C instead of paying the Unicode pipeline per character whenever one
        # non-ASCII character appears anywhere in a large prompt.
        for match in special.finditer(text):
            idx = match.start()
            norm.append(text[cursor:idx])
            origin.extend(range(cursor, idx))
            cursor = idx + 1
            if drop_controls and (
                _VIEW_CONTROL_RE.match(match.group()) or unicodedata.category(match.group()) == "Cs"
            ):
                continue
            for compatible in unicodedata.normalize("NFKC", match.group()):
                if _is_marker_ignorable(compatible):
                    continue
                folded = compatible.translate(_MULTIBYTE_TABLE)
                for candidate in folded:
                    norm.append("-" if unicodedata.category(candidate) == "Pd" else candidate)
                    origin.append(idx)
                    lookalike = lookalike or ord(candidate) in _LOOKALIKE_LATIN_TABLE
        norm.append(text[cursor:])
        origin.extend(range(cursor, len(text)))

        norm_str = "".join(norm)
        # A second reading with look-alike letters as Latin ones, only when the view
        # holds one. One letter maps to one letter, so ``origin`` serves both, and a
        # match in either one counts.
        views = (norm_str, norm_str.translate(_LOOKALIKE_LATIN_TABLE)) if lookalike else (norm_str,)
        raw = []
        for view in views:
            for pattern in patterns:
                for match in pattern.finditer(view):
                    start, end = match.span()
                    # Through the last matched char, in original coordinates.
                    raw.append((origin[start], origin[end - 1] + 1))

    return _merge_overlapping_spans(raw + kept)


def _structural_marker_spans(text: str, *, typed: bool = False) -> list[tuple[int, int]]:
    """Merged spans of all forgeable primary boundaries in original coords.

    Split out from :func:`_neutralize_structural_markers` so the same match set
    drives both rewriting and user-offset mapping. Controls are left out of the
    view, as for the fences, so one inside a boundary marker cannot hide it.
    """
    patterns = _TYPED_MARKER_RES if typed else _STRUCTURAL_MARKER_RES
    return _marker_spans(text, patterns, drop_controls=True)


def _apply_marker_spans(
    text: str,
    spans: list[tuple[int, int]],
    replacement: str = _STRUCTURAL_MARKER_NEUTRALIZED,
) -> str:
    """Rewrite each span of *text* with *replacement*."""
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for s, e in spans:
        if s < cursor:
            continue
        out.append(text[cursor:s])
        out.append(replacement)
        cursor = e
    out.append(text[cursor:])
    return "".join(out)


def _map_offset_through_spans(off: int, spans: list[tuple[int, int]]) -> int:
    """Map an offset in the ORIGINAL text to its offset after neutralization.

    Each rewritten span changes the length by ``len(placeholder) - (end-start)``,
    so an offset shifts by the sum of the deltas of every span that ends before
    it. An offset that falls INSIDE a rewritten span (the user's text opening
    with a forged marker, say) clamps to that span's start in output coords —
    the original bytes there are gone.
    """
    delta = 0
    placeholder = len(_STRUCTURAL_MARKER_NEUTRALIZED)
    for s, e in spans:
        if e <= off:
            delta += placeholder - (e - s)
        elif s < off:
            return s + delta  # inside the span: clamp to where it now starts
        else:
            break
    return off + delta


def neutralize_untrusted_text(text: str) -> str:
    """Neutralize untrusted fence markers and primary boundary markers in *text*.

    Public entry point for surfaces outside this module that frame untrusted
    content inside an untrusted-data fence: the result carries no fence marker
    (thread-parent or calendar-event) and no forgeable prompt boundary marker.
    Span-local, like both underlying scrubs.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return ctx._neutralize_structural_markers(_neutralize_fence_markers(text))


# The dashed turn fences the agent runtime frames a turn with
# (``--- CONTEXT ENTRY BEGIN ---`` ... ``--- USER MESSAGE BEGIN ---`` ...). Context
# text placed before the request carries none of them, so a copy found there is
# rewritten to ``[marker-removed]``. Matched on the same
# normalized view as every other marker (Unicode dashes fold to ``-``), with
# dashes required on at least one side so ordinary prose naming a "user message"
# is untouched.
#
# Deliberately NOT in ``_STRUCTURAL_MARKER_RES``: that set also scrubs the current
# turn and ``action_context``, and two surfaces put GENUINE dashed fences there --
# the OpenAI-compatible endpoint's flattened prompt (``dashboard/openai_compat.py``,
# which scrubs caller content with its own ``_CALLER_FENCE_RES``) and the Slack
# shortcut/option handlers' ``action_context``. So this scrub runs per untrusted
# context payload instead, through :func:`_neutralize_context_payload`.
#
# The leading ``(?<!-)`` starts a match only at the first dash of a run. Without
# it a long dash run with no fence after it is retried from every position, each
# retry re-scanning the rest of the run: quadratic in the run's length.
_DASHED_TURN_FENCE_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<!-)-{3,}\s*(?:CONTEXT\s*ENTRY|USER\s*MESSAGE)\s*(?:BEGIN|END)\b(?:\s*-{3,})?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:CONTEXT\s*ENTRY|USER\s*MESSAGE)\s*(?:BEGIN|END)\s*-{3,}",
        re.IGNORECASE,
    ),
)


def _neutralize_dashed_turn_fences(text: str) -> str:
    """Replace dashed turn fences in *text*; span-local like the other scrubs."""
    return _apply_marker_spans(text, _marker_spans(text, _DASHED_TURN_FENCE_RES))


def _neutralize_context_payload(text: str, *, keep: str = "") -> str:
    """Scrub one untrusted payload ``build_message`` places ahead of the request.

    The primary bracket boundaries plus the dashed turn fences. Used for the
    session-context tail, conversation replay, channel and thread history and the
    request-prefix channel (which carries a cron job's previous-run result).

    *keep* is a trusted block the gateway minted inside *text* (the session
    context's ``[TOOL NAMES]`` block): each exact copy stays as it is and the text
    around it is scrubbed. A planted exact copy says only what the real one says.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if keep and keep in text:
        return keep.join(_neutralize_context_payload(part) for part in text.split(keep))
    return ctx._neutralize_structural_markers(_neutralize_dashed_turn_fences(text))


# Frames a stored lesson must not carry into the per-message lessons block: the
# lesson frames, which a lesson could close early and then speak outside, and the
# skill frame the block follows.
_TURN_LESSON_FRAME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*LEARNED\s*(?:CORRECTIONS|EXPERIENCE)\b", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*LEARNED\s*(?:CORRECTIONS|EXPERIENCE)\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*SKILL\s*:", re.IGNORECASE),
    re.compile(r"\[\s*END\s*OF\s*SKILL\s*\]", re.IGNORECASE),
)


def _scrub_turn_lesson(text: str) -> str:
    """One stored lesson, made safe to place in the per-message lessons block.

    A lesson is untrusted: a rule can be inferred from a conversation or imported.
    Besides the primary boundary markers it loses the member-authority markers a
    private member runs under and the lesson and skill frame markers, so it can
    neither close its own frame nor open one that reads as a member rule or a
    skill. Span-local, like the scrubs it composes.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    framed = _apply_marker_spans(text, _marker_spans(text, _TURN_LESSON_FRAME_RES))
    scrubbed = ctx._neutralize_structural_markers(_scrub_member_payload(framed))
    return scrubbed.translate(_MULTIBYTE_TABLE)


def _neutralize_reply_format_markers(text: str) -> str:
    """Neutralize only reply-format headers in an assembled prompt segment.

    This is the centralized minting guard: all content already assembled before
    the trusted reply-format block passes through it, regardless of which
    current or future source produced that content. Other trusted structural
    markers remain untouched.
    """
    spans = _marker_spans(text, (_REPLY_FORMAT_RULES_RE,))
    return _apply_marker_spans(text, spans)


# kiro-cli task_executor slices strings at fixed byte offsets (e.g. 4096).
# Multi-byte UTF-8 chars straddling the boundary cause a Rust panic:
#   "byte index 4096 is not a char boundary; it is inside '—'"
# Workaround: replace common multi-byte punctuation with ASCII equivalents.
# TODO: revert once kiro-cli ships its truncate_safe fix.
_MULTIBYTE_TABLE = str.maketrans(
    {
        "\u2014": "--",  # em dash
        "\u2013": "-",  # en dash
        "\u2018": "'",  # left single quote
        "\u2019": "'",  # right single quote
        "\u201c": '"',  # left double quote
        "\u201d": '"',  # right double quote
        "\u2026": "...",  # ellipsis
        "\u00a0": " ",  # non-breaking space
        "\u2022": "-",  # bullet
        "\u2192": "->",  # rightwards arrow (→) — caused 5 kiro-cli panics
        "\u2190": "<-",  # leftwards arrow (←)
        "\u2194": "<->",  # left right arrow (↔)
        "\u21d2": "=>",  # rightwards double arrow (⇒)
        "\u2713": "[x]",  # check mark (✓)
        "\u2717": "[ ]",  # ballot x (✗)
        "\u00d7": "x",  # multiplication sign (×)
        # Known gap: accented chars (e.g. \u00e9) and emoji are not replaced here.
        # They are legitimate content; stripping them would be lossy. The real fix
        # is kiro-cli's truncate_safe.
    }
)
