"""Title generation — auto-title and rename."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from aiohttp import web  # noqa: F401 - read by the composed chat_title_explicit

from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ui_language_tag
from kiro_crew.dashboard.app_title_notice import (  # noqa: F401 - drop_title_notice: chat_title_explicit
    after_title_check,
    drop_title_notice,
)
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_folder_suggest import maybe_suggest_folder
from kiro_crew.dashboard.chat_title_prompt import (
    DEFAULT_TITLE_INSTRUCTIONS,
    TITLE_MAX_CHARS,
    first_title_prompt,
    refresh_prompt,
)
from kiro_crew.dashboard.chat_utils import (
    apply_pending_slot_memory_mode,
    effective_session_key,
    restore_replacement_if_handover_did_not_land,
    slot_history_key,
    tighten_replacement_to_restricted_original,
)
from kiro_crew.dashboard.prompt_handoff import turn_handed_off
from kiro_crew.dashboard.slot_ownership import slot_not_found  # noqa: F401 - chat_title_explicit
from kiro_crew.dashboard.state import (  # noqa: F401 - NEW_SESSION_TITLE: chat_title_fallback
    NEW_SESSION_TITLE,
    DashboardState,
    _ChatSlot,
)
from kiro_crew.dashboard.title_audit import (  # noqa: F401 - read by chat_title_explicit
    record_manual_rename,
    record_rename_route_access,
)
from kiro_crew.execution_context import canonical_memory_mode, stricter_memory_mode
from kiro_crew.history import HUMAN_TURN_META_KEY, is_incognito_transcript
from kiro_crew.history_schema import is_retracted_steer_row
from kiro_crew.imessage.plaintext import _grapheme_boundary, _grapheme_end
from kiro_crew.label_guard import (
    TITLE_WRAP_CHARS,
    ends_like_sentence,
    is_small_talk,
    is_verdict_reply,
    keep_paired_marks,
    looks_like_prose,
    unspaced_script_chars,
    without_outer_marks,
)
from kiro_crew.llm_helpers import BackgroundAdmissionRefused, run_bg_oneliner
from kiro_crew.members import DM_SLOT_MODE
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.messaging.outbound_files import angle_destination_close
from kiro_crew.messaging.split import FENCE_CLOSE, FENCE_OPEN, iter_fence_lines
from kiro_crew.mrkdwn_title import (  # noqa: F401 - the last two: chat_title_fallback
    is_slack_slot,
    is_slack_text_row,
    slack_title_text,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.transcript_witness import TranscriptWitness

logger = logging.getLogger(__name__)

# Max turns to attempt auto-titling before giving up
_TITLE_MAX_ATTEMPTS = 5

# Title provenance. "auto" marks a title written by the background titler (LLM
# or its truncated-message fallback) — refreshable. "user" marks a manual
# rename — final: the background refresh never touches it. Persisted as
# ``title_origin`` next to the title and rehydrated in chat_persistence; a
# legacy title with no stored origin rehydrates as "user" so a possibly-manual
# name is never rewritten. "member" marks the crewmate name stored on its own DM
# thread (``name_member_thread``): final for every background path like "user",
# but opening the thread may replace it, so a renamed crewmate's thread follows.
# "agent" marks a name the session's own agent set with ``chat_rename``: final like "user"
# for every background path, replaced by any later rename; an older version reads it as "user".
_TITLE_ORIGIN_AUTO = "auto"
_TITLE_ORIGIN_USER = "user"
_TITLE_ORIGIN_MEMBER = "member"
_TITLE_ORIGIN_AGENT = "agent"
_TITLE_ORIGINS = frozenset(
    {_TITLE_ORIGIN_AUTO, _TITLE_ORIGIN_USER, _TITLE_ORIGIN_MEMBER, _TITLE_ORIGIN_AGENT}
)
# The titled origins ``chat_rename`` may replace, none chosen by a person. An allowlist, so a
# slot titled with no recorded origin (a session created with a title) is protected at once.
_AGENT_REPLACEABLE_ORIGINS = frozenset(
    {_TITLE_ORIGIN_AUTO, _TITLE_ORIGIN_MEMBER, _TITLE_ORIGIN_AGENT}
)

# Leading marker a fork child's title carries (``chat_fork.fork_slot``). The
# sidebar renders no separate fork glyph, so the marker is how a fork stays
# recognisable; ``refresh_forked_title`` and ``maybe_refresh_title`` keep it in
# front of a name they replace.
FORK_TITLE_MARKER = "↳ "

# Generations one fork's title pass may spend. The second exists only for a
# question the user typed into the child while the first was generating, so
# the name follows the newest question instead of a stale one; a third newer
# question leaves the fork title as it is and the ordinary refresh takes over.
_FORK_TITLE_MAX_PASSES = 2

# User-message counts at which an AUTO title is re-examined in the background.
# The first title is generated from the very first message, before the real
# task has emerged; by turn 8 the session's actual topic is visible, and 24
# catches long sessions that pivoted. This built-in schedule spends at most TWO
# extra background one-liner calls per session lifetime. The opt-in
# ``dashboard.title_refresh_every_turns`` cadence replaces it with one call per
# N user turns, bounded only by the turns the session holds (see
# ``_title_refresh_due``). Either way a milestone is attempt-counted (a
# KEEP/SKIP/error consumes it; see maybe_refresh_title), and the consumed mark
# is persisted so restarts cannot re-spend it.
_TITLE_REFRESH_MILESTONES: tuple[int, ...] = (8, 24)


def _title_refresh_due(mark: int, user_count: int, every: int, milestones: tuple[int, ...]) -> bool:
    """Whether an AUTO title is due a refresh at ``user_count`` user turns.

    ``milestones`` is the fixed schedule for this slot: the built-in
    ``_TITLE_REFRESH_MILESTONES``, plus the early milestone for a low-signal
    title. ``every > 0`` is the ``dashboard.title_refresh_every_turns`` cadence,
    which REPLACES the built-in milestones with N, 2N, 3N, ... while keeping the
    early one: due when the latest multiple of N at or below ``user_count`` has
    not been consumed yet. Like the milestones it is attempt-counted through
    ``mark``, and a session that crossed several multiples since its last
    attempt gets one refresh, not a catch-up burst.
    """
    if every > 0:
        milestones = tuple(m for m in milestones if m not in _TITLE_REFRESH_MILESTONES)
        if (user_count // every) * every > mark:
            return True
    return any(mark < m <= user_count for m in milestones)


def _rehydrated_refresh_mark(mark: int, user_count: int) -> int:
    """Re-base a persisted refresh mark against the user turns a reload holds.

    A rehydrated slot holds only its latest rows (500 per loader), so its user
    count restarts below the count the session had reached, while ``mark`` is
    restored verbatim. Left alone, a cadence mark above the restored count
    keeps ``_title_refresh_due`` silent until the count climbs past the mark
    again, one turn at a time. Pulling the mark down to the restored count lets
    the ``title_refresh_every_turns`` cadence continue from that count, at the
    next multiple of N above it; when the floor below holds the mark above the
    restored count, the cadence resumes after that fixed milestone instead, not
    after the restored count.

    The floor is the largest fixed milestone at or below ``mark``, including
    the low-signal early milestone, or zero when none qualifies. It keeps every
    fixed milestone covered by ``mark`` spent while allowing a cadence mark
    between fixed milestones to follow the restored count. A mark at or below
    the restored count is returned unchanged.

    Applied once, at rehydrate, over the loaded window. Never re-applied lazily
    from ``maybe_refresh_title``: ``_ChatSlot.append`` trims the live window one
    row at a time at ``_MAX_SLOT_MESSAGES``, so a mark re-based against a count
    that oscillates there would fire on every dip.
    """
    fixed_milestones = (_TITLE_EARLY_REFRESH_MILESTONE, *_TITLE_REFRESH_MILESTONES)
    floor = max(
        (milestone for milestone in fixed_milestones if milestone <= mark),
        default=0,
    )
    return max(min(mark, user_count), floor)


def _title_refresh_every() -> int:
    """Read ``dashboard.title_refresh_every_turns``; 0 on any failure.

    Read per turn (the load is mtime-cached) so a change in Settings applies to
    the next turn without a restart. **Call this OFF the event loop**, for the
    same reason as :func:`_ui_language`. A failed read falls back to the
    built-in schedule, the bounded one, never to an unbounded cadence.
    """
    try:
        return int(KiroCrewConfig.load().dashboard.title_refresh_every_turns)
    except Exception:
        logger.debug("title_refresh_every_turns lookup failed; using built-in milestones")
        return 0


def _title_refresh_enabled() -> bool:
    """Read ``dashboard.title_refresh_enabled``; its default, True, on any failure.

    Read per turn and OFF the event loop, like :func:`_title_refresh_every`.
    """
    try:
        return bool(KiroCrewConfig.load().dashboard.title_refresh_enabled)
    except Exception:
        logger.debug("title_refresh_enabled lookup failed; refresh stays on")
        return True


def _title_refresh_settings() -> tuple[bool, int]:
    """Both refresh settings, read in one hop off the event loop."""
    return _title_refresh_enabled(), _title_refresh_every()


# Extra refresh milestone for a title born LOW-SIGNAL (see
# ``_is_low_signal_title``): a first message dominated by a pasted link or an
# opaque ticket identifier gives the initial titler nothing but the link to
# restate, so the name stays a URL/id echo until user-turn 8 — forever, for the
# common one-message "investigate this ticket" session. Once the first turn's
# transcript exists the real topic is visible, so the refresh becomes due at
# ONE user message instead. Gated by ``slot._title_low_signal`` (set when an
# auto title or its fallback is written, by a deterministic text test — no
# extra LLM call; the refresh reads it only once the title is locked), so
# an ordinary session whose opening message named its topic never spends this:
# at most ONE extra one-liner per session lifetime, attempt-counted exactly
# like the ordinary milestones. For a plain fallback a SKIP locked with the reply
# in view it is due at a later user turn (``_skip_settled_early_refresh``): that
# SKIP already answered what this refresh would ask of the same rows.
_TITLE_EARLY_REFRESH_MILESTONE = 1

# Transcript window for every title prompt, in messages. The initial prompt
# reads the FIRST window (a session's opening turns state its topic), while the
# refresh prompt and the manual regenerate endpoint read the LAST window (both
# exist to name the topic the session has drifted TO). One constant keeps the
# three slice sites in lock-step so the windows cannot drift apart silently.
_TITLE_PROMPT_WINDOW = 10

# The message roles that carry conversational content. ``_prompt_lines`` keeps
# only these, and a caller that windows the raw message list BEFORE prompting
# must filter to them first — the raw list interleaves tool/permission/status
# rows, so a raw window over a tool-heavy stretch can hold zero usable lines.
_TITLE_PROMPT_ROLES = ("user", "assistant")

# Only a small amount of user text can influence a 200-character title prompt.
# Allow enough bounded source for every dashboard attachment to precede it, then
# cap the retained text separately after generated references are removed.
_TITLE_TEXT_LIMIT = 16_384
_TITLE_MAX_ATTACHMENT_FILES = 20
_TITLE_MAX_ATTACHMENT_PATH_LENGTH = 4_096
# Total budget for ALL substituted attachment labels in one message, and the cap
# for any single label. Bounded so a message carrying 20 deep paths cannot push
# the real user text out of the prompt window.
_TITLE_MAX_ATTACHMENT_LABEL_BUDGET = 80
_TITLE_MAX_ATTACHMENT_LABEL_LENGTH = _TITLE_MAX_ATTACHMENT_LABEL_BUDGET // 2
_TITLE_SOURCE_SCAN_LIMIT = _TITLE_TEXT_LIMIT + _TITLE_MAX_ATTACHMENT_FILES * (
    _TITLE_MAX_ATTACHMENT_PATH_LENGTH + 32
)

# Titling is a trivial 3-6 word task, but it must NOT pin a cheap model by id: a
# hardcoded model id is not governance-aware, and on an account/partition that
# does not serve that model the wire rejects it with ``Invalid model ID``.
# ``"auto"`` means "inherit
# the session's governed default" — ``run_bg_oneliner`` skips the per-session
# set_model override for auto, so titling runs on the backend-resolved entitled
# model instead of a literal the account may not have.
_TITLE_MODEL = "auto"
#: Bound on one title call, initial or refresh: the same 30 s the folder icon and
#: folder suggestion one-liners use. A title that misses it falls back as on error.
_TITLE_TIMEOUT_SECS = 30.0

# Per-word delay for the word-by-word title reveal animation. LLM chunk
# streaming arrives in a sub-second burst (too fast to perceive), so the reveal
# is paced deterministically instead.
_TITLE_REVEAL_STEP_SECS = 0.09

# Characters revealed per step for a title in a script written without spaces.
# Two keeps the number of steps (and so the animation's duration) in the same
# range as the word-by-word reveal of an equivalent latin title.
_TITLE_REVEAL_CHAR_CHUNK = 2

# Per-line transcript budget, and the marker appended when ``_prompt_lines``
# spends it. A blind slice at the budget lands mid-word, and that ragged edge is
# a visible anomaly: the model reads it as corrupted input and reports it
# ("The message is truncated mid-sentence, so the topic is unclear") instead of
# naming the topic. That is NOT the refusal the prompt's "never explain" rule
# covers — the model is flagging damage, not declining — so the fix is to make
# the excerpt read as deliberately bounded rather than broken.
#
# The bracketed ellipsis is the conventional editorial mark for text elided BY
# THE QUOTER, which is exactly the semantics needed, and it is script-neutral —
# the prompt is issued in any UI language, and a word like "truncated" is
# vocabulary the model could echo into the title itself.
_TITLE_LINE_BUDGET = 200
_TITLE_TRUNCATION_MARKER = " […]"

# Smallest share of the budget a word-boundary trim may leave. Trimming back to
# the last space is right for prose, where that space sits within one word of
# the budget, but wrong when the budget ends inside a single enormous token (a
# URL, a base64 blob): there the last space can be at index 1, and honouring it
# would discard nearly the whole line to avoid a ragged edge INSIDE a token that
# has no word boundaries to respect. Below the floor the hard slice is kept — it
# is still bounded, and still marked.
_TITLE_LINE_MIN_KEEP = _TITLE_LINE_BUDGET // 2

# Appended to the instruction section of BOTH title prompts — deliberately
# OUTSIDE the delimited transcript, mirroring the language directive. The marker
# has to sit inside the transcript to be adjacent to the line it describes, so a
# message can forge one; a forged marker is inert (it claims a complete line was
# shortened, which changes no behaviour), whereas the IMPERATIVE below would
# redirect the model if it were forgeable. Authority outside, locator inside.
_TITLE_TRUNCATION_NOTE = (
    "A line ending in {marker} was shortened by us to fit a length budget, not "
    "damaged: name the topic from what remains, and never remark on the "
    "shortening.\n\n"
).format(marker=_TITLE_TRUNCATION_MARKER.strip())

# The refusal/prose and verdict checks are shared with every other label path
# (Slack/Telegram title, nav link chips, session summary) so they cannot drift;
# the private names are kept because the reveal and the tests use them.
_unspaced_script_chars = unspaced_script_chars
_looks_like_prose = looks_like_prose
_is_verdict_reply = is_verdict_reply
_is_small_talk = is_small_talk


def _strip_code_fence_lines(content: str) -> str:
    """*content* without its code-fence opener and closer lines, keeping the code inside.

    Lines are classified in fence context, so a shorter fence-like line inside a
    longer fence, or a would-be closer with an info string, stays as code.
    """
    return "\n".join(
        line for line, role in iter_fence_lines(content) if role not in (FENCE_OPEN, FENCE_CLOSE)
    )


def _strip_markdown_images(content: str, *, drop_trailing_partial: bool = False) -> str:
    """Remove dashboard-generated image blocks in one forward pass.

    Dashboard image references use the fixed ``![image](path)`` form on their
    own lines. Requiring that shape preserves escaped and code-quoted Markdown
    written by the user while balanced-parenthesis tracking handles filenames
    such as ``screenshot(1).jpg`` without regex backtracking. A ``<...>``
    destination, where the composer puts a path whose parentheses may not
    balance, is one token: no parenthesis inside it moves the depth.
    """
    prefix = "![image]("
    chunks: list[str] = []
    cursor = 0
    while True:
        image_start = content.find(prefix, cursor)
        if image_start < 0:
            chunks.append(content[cursor:])
            break

        if image_start > 0 and content[image_start - 1] != "\n":
            chunks.append(content[cursor : image_start + 1])
            cursor = image_start + 1
            continue

        index = image_start + len(prefix)
        if content.startswith("<", index):
            angle_close = angle_destination_close(content, index)
            if angle_close != -1:
                index = angle_close + 1
        depth = 1
        while index < len(content) and depth and content[index] not in "\r\n":
            char = content[index]
            if char == "\\" and index + 1 < len(content):
                index += 2
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1

        if depth or (index < len(content) and content[index] not in "\r\n"):
            if drop_trailing_partial and index == len(content):
                chunks.append(content[cursor:image_start])
                break
            chunks.append(content[cursor : image_start + 1])
            cursor = image_start + 1
            continue

        chunks.append(content[cursor:image_start])
        chunks.append(" ")
        cursor = index

    return "".join(chunks)


def _attachment_labels(paths: tuple[str, ...]) -> dict[str, str]:
    """Map each attachment path to its title label: the trailing path segment.

    Titles keep the name rather than the full path: the path is noise and can
    leak a directory layout, but the name is usually the whole topic. A label is
    widened leftwards while it collides, because three files all named
    ``report.pdf`` would otherwise read as "report.pdf and report.pdf and
    report.pdf". Mirrors the disambiguation the composer applies to chips.
    """
    normalized = {p: p.replace("\\", "/").rstrip("/") for p in paths if p}
    labels: dict[str, str] = {}
    for original, norm in normalized.items():
        segments = [s for s in norm.split("/") if s]
        if not segments:
            labels[original] = ""
            continue
        depth = 1
        while depth < len(segments):
            mine = "/".join(segments[-depth:])
            clash = any(
                other != norm
                and "/".join([s for s in other.split("/") if s][-depth:]) == mine
                for other in normalized.values()
            )
            if not clash:
                break
            depth += 1
        labels[original] = "/".join(segments[-depth:])[:_TITLE_MAX_ATTACHMENT_LABEL_LENGTH]
    return labels


def _strip_attached_file_tokens(
    content: str,
    attached_files: tuple[str, ...] = (),
    *,
    drop_trailing_partial: bool = False,
    labels: dict[str, str] | None = None,
    budget: list[int] | None = None,
    label_prefix: str = "",
) -> str:
    """Replace dashboard-generated ``[attached_file N] path`` references.

    The marker and its full path are replaced by the attachment's disambiguated
    NAME, not dropped. Dropping them left an attachment-only message with no
    content at all: "compare [attached_file 1] /a/x.txt and [attached_file 2]
    /b/y.txt" collapsed to "compare   and", and an attachment-only message
    collapsed to a single space. The titling model correctly answered SKIP for
    those, so every such chat fell back to a truncated default name. The name
    preserves the topic while still keeping the full path out of the title.

    ``labels`` maps path -> replacement name (see ``_attachment_labels``); pass
    ``None`` to keep the historical drop-to-space behaviour. ``budget`` is a
    single-element list carrying the remaining label allowance, so a message with
    many attachments substitutes the first few and collapses the rest rather than
    crowding out the user's own words. ``label_prefix`` is written before each
    substituted name, so a reader elsewhere (the cross-surface echo) can tell an
    attachment from a word the user typed.

    Current dashboard messages store paths in token-index order, making each
    lookup constant-time. The whitespace-delimited fallback preserves support
    for older messages without metadata.
    """
    remaining = budget if budget is not None else [_TITLE_MAX_ATTACHMENT_LABEL_BUDGET]
    prefix = "[attached_file "
    chunks: list[str] = []
    cursor = 0
    while True:
        token_start = content.find(prefix, cursor)
        if token_start < 0:
            chunks.append(content[cursor:])
            break

        if token_start > 0 and not content[token_start - 1].isspace():
            chunks.append(content[cursor : token_start + 1])
            cursor = token_start + 1
            continue

        index = token_start + len(prefix)
        digits_start = index
        # ASCII only: ``isdigit`` admits ``²`` and the like, which ``int`` rejects.
        while index < len(content) and content[index] in "0123456789":
            index += 1
        digit_count = index - digits_start
        if not 1 <= digit_count <= 2 or not content.startswith("] ", index):
            chunks.append(content[cursor : token_start + 1])
            cursor = token_start + 1
            continue

        token_index = int(content[digits_start:index])
        path_start = index + 2
        expected_path = (
            attached_files[token_index - 1] if 1 <= token_index <= len(attached_files) else ""
        )
        path_end = path_start
        if expected_path and content.startswith(expected_path, path_start):
            candidate_end = path_start + len(expected_path)
            if candidate_end == len(content) or content[candidate_end].isspace():
                path_end = candidate_end
        elif (
            drop_trailing_partial
            and expected_path
            and expected_path.startswith(content[path_start:])
        ):
            path_end = len(content)

        if path_end == path_start:
            while path_end < len(content) and not content[path_end].isspace():
                path_end += 1
        if path_end == path_start:
            chunks.append(content[cursor : token_start + 1])
            cursor = token_start + 1
            continue

        chunks.append(content[cursor:token_start])
        # Substitute the attachment's name, not a bare space. `labels=None`
        # preserves the historical drop for callers that only want the text.
        if labels is None:
            label = ""
        else:
            label = labels.get(expected_path, "")
            if not label:
                # Older message with no metadata: derive the label from whatever
                # the whitespace scan captured.
                scanned = content[path_start:path_end].strip()
                label = scanned.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
                label = label[:_TITLE_MAX_ATTACHMENT_LABEL_LENGTH]
            if len(label) > remaining[0]:
                # Budget spent — collapse the rest so the user's own text keeps
                # its place in the transcript line.
                label = ""
            else:
                remaining[0] -= len(label)
        chunks.append(f" {label_prefix}{label} " if label else " ")
        cursor = path_end

    return "".join(chunks)


def _message_attachment_paths(message: dict[str, Any]) -> tuple[str, ...]:
    """Return bounded, index-preserving paths from dashboard message metadata."""
    meta = message.get("meta")
    if not isinstance(meta, dict):
        return ()
    files = meta.get("files")
    if not isinstance(files, list):
        return ()
    return tuple(
        path if isinstance(path, str) and 0 < len(path) <= _TITLE_MAX_ATTACHMENT_PATH_LENGTH else ""
        for path in files[:_TITLE_MAX_ATTACHMENT_FILES]
    )


def _title_text(
    content: str,
    attached_files: tuple[str, ...] = (),
    *,
    substitute_labels: bool = False,
    strip_code_fences: bool = False,
) -> str:
    """Return bounded message text suitable for title generation.

    A bounded allowance large enough for every accepted attachment is sanitized
    first, so generated paths cannot crowd later user text out of the retained
    title input. The normalized user text is capped separately.

    ``substitute_labels`` replaces each attachment marker with the attachment's
    disambiguated NAME instead of dropping it. Only the LLM prompt path sets it:
    the model needs a topic to title, and dropping the markers left it with
    "compare   and". The FALLBACK title path deliberately leaves it off -- that
    path is a raw slice of user text with no model to interpret it, so a bare
    filename reads worse than the "New session" label it already falls back to.

    ``strip_code_fences`` drops code-fence opener and closer lines and keeps the code
    between them. The fallback title path sets it, since its whitespace join
    would otherwise make a fence line such as "```python" the title's first word.
    """
    source_was_truncated = len(content) > _TITLE_SOURCE_SCAN_LIMIT
    content = content[:_TITLE_SOURCE_SCAN_LIMIT]
    if strip_code_fences:
        content = _strip_code_fence_lines(content)
    content = _strip_markdown_images(content, drop_trailing_partial=source_was_truncated)
    content = _strip_attached_file_tokens(
        content,
        attached_files,
        drop_trailing_partial=source_was_truncated,
        labels=_attachment_labels(attached_files) if substitute_labels else None,
        budget=[_TITLE_MAX_ATTACHMENT_LABEL_BUDGET],
    )
    return " ".join(content.split())[:_TITLE_TEXT_LIMIT]


def _ui_language() -> str:
    """Workspace UI language as a BCP-47 tag, or ``""`` when it is unknown.

    ``""`` covers both "never chosen" (the config's follow-the-browser sentinel,
    resolved in the SPA where the backend cannot see it) and a malformed stored
    value. Titling then runs with no language directive at all, exactly as it did
    before — the model keeps mirroring the conversation, which is the best guess
    available when the preference is genuinely unknown.

    Read per generation (the load is mtime-cached) rather than captured at
    import, so changing the language in Settings applies to the next titled chat
    without restarting the gateway. Best-effort: any failure titles without a
    directive rather than failing the title.

    **Call this OFF the event loop.** ``KiroCrewConfig.load()`` stats, reads and
    JSON-parses a file; the cache makes the steady state a single ``stat``, but
    the cold and post-change paths are real synchronous file IO, which
    ``AUTOSDE.yaml``'s ``no-blocking-call-on-event-loop`` prohibits on the
    gateway's single loop. ``_generate_title_via_kiro`` dispatches it to a worker
    thread, the same way ``_persist_title`` offloads its history write.
    """
    try:
        return ui_language_tag(KiroCrewConfig.load())
    except Exception:
        logger.debug("UI language lookup failed; titling without a language directive")
        return ""


@dataclass(frozen=True)
class _TitleCallSettings:
    """The configuration one title call, initial or refresh, runs with."""

    ui_language: str
    instructions: str


_UNCONFIGURED_TITLE_CALL = _TitleCallSettings(
    ui_language="", instructions=DEFAULT_TITLE_INSTRUCTIONS
)


def _title_call_settings() -> _TitleCallSettings:
    """The current :class:`_TitleCallSettings`, from one config read.

    Read per generation, so a change in Settings applies to the next title
    without a restart. **Call this OFF the event loop**, for the same reason as
    :func:`_ui_language`. A failed read titles as an unconfigured install does.
    """
    try:
        cfg = KiroCrewConfig.load()
        return _TitleCallSettings(
            ui_language=ui_language_tag(cfg),
            instructions=cfg.dashboard.title_instructions or DEFAULT_TITLE_INSTRUCTIONS,
        )
    except Exception:
        logger.debug("title settings lookup failed; titling with the defaults")
        return _UNCONFIGURED_TITLE_CALL


def _bounded_prompt_line(content: str) -> tuple[str, bool]:
    """Bound ``content`` to ``_TITLE_LINE_BUDGET``, marked, at a word boundary.

    Returns the bounded text and whether it was shortened. Content that fits the
    budget is returned byte for byte — the overwhelming majority of transcript
    lines, and none of them should pay for this.

    Trimming back to the last space is what keeps the excerpt from ending
    mid-word; ``_TITLE_LINE_MIN_KEEP`` is what keeps that trim from gutting a
    line whose budget ends inside one unbroken token. Either way the result
    carries ``_TITLE_TRUNCATION_MARKER``, so a shortened line always announces
    itself even when no boundary was available to trim to.
    """
    if len(content) <= _TITLE_LINE_BUDGET:
        return content, False
    head = content[:_TITLE_LINE_BUDGET]
    boundary = head.rfind(" ")
    if boundary >= _TITLE_LINE_MIN_KEEP:
        head = head[:boundary]
    return head.rstrip() + _TITLE_TRUNCATION_MARKER, True


def _prompt_lines(messages: list[dict[str, Any]]) -> tuple[list[str], bool]:
    """Shape messages into bounded ``role: text`` transcript lines.

    ``_TITLE_LINE_BUDGET`` is the token ceiling for BOTH title prompts:
    ``_TITLE_PROMPT_WINDOW`` lines of at most that many chars (plus a role
    prefix, and ``_TITLE_TRUNCATION_MARKER`` on any line that spent the budget)
    keeps a titling call around half a KB of transcript regardless of how large
    the conversation is.

    Also reports whether any line was shortened, so a caller adds
    ``_TITLE_TRUNCATION_NOTE`` only when the transcript really does carry a
    marker for it to explain. Deriving that from the returned lines instead
    would let a message containing the marker literal decide what the
    instruction section says.
    """
    lines: list[str] = []
    truncated = False
    for m in messages:
        role = m.get("role", "")
        content = _title_text(
            m.get("content", ""), _message_attachment_paths(m), substitute_labels=True
        )
        if role in _TITLE_PROMPT_ROLES and content:
            bounded, was_cut = _bounded_prompt_line(content)
            truncated = truncated or was_cut
            lines.append(f"{role}: {bounded}")
    return lines, truncated


def _conversation_rows(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``_TITLE_PROMPT_ROLES`` rows of *messages*, in order (idempotent)."""
    return [m for m in messages if m.get("role") in _TITLE_PROMPT_ROLES]


def _is_compaction_notice(message: dict[str, Any]) -> bool:
    meta = message.get("meta")
    return isinstance(meta, dict) and meta.get("kind") == "compaction"


# How a completed compaction's notice opens when it carries the summary
# (``chat_utils._broadcast_compaction_result`` and ``/compact``).
_COMPACTION_SUMMARY_LEAD = "Conversation compacted:"


def _is_compaction_summary(message: dict[str, Any]) -> bool:
    """A completed compaction's notice that carries the summary text.

    A failed compaction and the memory guard's notice share the ``kind`` but
    carry no summary.
    """
    content = message.get("content")
    return (
        _is_compaction_notice(message)
        and isinstance(content, str)
        and content.startswith(_COMPACTION_SUMMARY_LEAD)
        and bool(content[len(_COMPACTION_SUMMARY_LEAD) :].strip())
    )


def _session_title_window(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows a title prompt reads to name a WHOLE session, oldest first.

    The opening user message (it usually names the topic), the latest
    compaction summary (what the session was about before its context was
    cut), and the newest conversation rows (what it is about now), within
    ``_TITLE_PROMPT_WINDOW`` rows in all. Tool, permission and status rows are
    dropped BEFORE the tail is taken, so a tool-heavy turn cannot window the
    conversation out, and other compaction notices are dropped as noise. The
    two anchor rows take the tail's oldest slots, so the prompt costs what it
    did before: at most ten ``_TITLE_LINE_BUDGET`` lines.

    shortcut: "opening" is the first user row the slot holds. A session
    reloaded from history holds only its latest rows, so there it is the
    oldest row kept, and the compaction summary carries the topic; read the
    transcript's first row from disk if that proves too weak.
    """
    convo = _conversation_rows(messages)
    summary = next(
        (i for i in range(len(convo) - 1, -1, -1) if _is_compaction_summary(convo[i])), None
    )
    rows = [i for i, m in enumerate(convo) if not _is_compaction_notice(m)]
    opening = next(
        (
            i
            for i in rows
            if convo[i].get("role") == "user"
            and _title_text(convo[i].get("content", ""), _message_attachment_paths(convo[i]))
        ),
        None,
    )
    anchors = {i for i in (opening, summary) if i is not None}
    keep = anchors.union(rows[-(_TITLE_PROMPT_WINDOW - len(anchors)) :])
    return [convo[i] for i in sorted(keep)]


def _build_title_prompt(
    messages: list[dict[str, Any]],
    *,
    ui_language: str = "",
    instructions: str = DEFAULT_TITLE_INSTRUCTIONS,
    current_title: str = "",
) -> str | None:
    """Build a title generation prompt from conversation messages.

    ``ui_language`` is a validated BCP-47 tag (see ``_ui_language``); ``""``
    omits the language directive entirely (the default auto-language prompt). The
    directive is placed OUTSIDE the delimited transcript, so a message that
    quotes it cannot restate it as data. ``instructions`` say how the title
    should read (see ``_title_call_settings``). ``current_title`` is the name
    "Regenerate title" replaces, or ``""`` for a session's first title.

    Reads the first ``_TITLE_PROMPT_WINDOW`` conversation rows: tool rows are
    dropped before the window is taken, so a first turn with tool calls still
    shows the model its answer.
    """
    lines, truncated = _prompt_lines(_conversation_rows(messages)[:_TITLE_PROMPT_WINDOW])
    if not lines:
        return None
    return first_title_prompt(
        "\n".join(lines),
        instructions=instructions,
        ui_language=ui_language,
        truncation=_TITLE_TRUNCATION_NOTE if truncated else "",
        current_title=current_title[:TITLE_MAX_CHARS],
    )


def _build_refresh_prompt(
    messages: list[dict[str, Any]],
    current_title: str,
    *,
    ui_language: str = "",
    instructions: str = DEFAULT_TITLE_INSTRUCTIONS,
) -> str | None:
    """Build the title REFRESH prompt (see ``maybe_refresh_title``).

    Reads :func:`_session_title_window`: the opening message and the latest
    compaction summary beside the newest conversation rows, so the model judges
    the title against the whole session, not only its last steps, and still
    sees a topic it has drifted TO. Same per-line bounds and row count as the
    initial prompt, so a refresh call costs the same as an initial titling call.
    """
    lines, truncated = _prompt_lines(_session_title_window(messages))
    if not lines:
        return None
    return refresh_prompt(
        "\n".join(lines),
        current_title[:TITLE_MAX_CHARS],
        instructions=instructions,
        ui_language=ui_language,
        truncation=_TITLE_TRUNCATION_NOTE if truncated else "",
    )


def _clean_title(s: str) -> str:
    """Normalize a (partial or final) LLM title: keep the first line only,
    then trim whitespace and wrapping quotes/period, in their ASCII and
    full-width/CJK forms alike.

    The first-line reduction mirrors the rule ``messaging/auto_title
    .clean_title`` states as "Keeps the first line only": it collapses
    ``SKIP\\n\\n<reason>`` back to the bare control word, and keeps a title the
    model followed with an unasked-for explanation. Both strip leading
    whitespace BEFORE the split, so a reply opening with a blank line keeps its
    title rather than reducing to the blank line.

    A CJK mark the trim took goes back when the mark it pairs with sits inside
    the title (``label_guard.keep_paired_marks``): "《三体》读后感" keeps both marks, while
    a pair wrapping the whole title is still trimmed.
    """
    line = s.strip().split("\n", 1)[0].strip()
    return keep_paired_marks(line, line.strip(TITLE_WRAP_CHARS).strip())


def _title_reveal_prefixes(title: str) -> list[str]:
    """Cumulative prefixes to stream for the reveal, EXCLUDING the full title.

    The caller pushes the complete title itself, so the last prefix here is
    always strictly shorter than *title*.

    Space-delimited titles step one word at a time. A title in a script written
    without spaces is a single ``str.split`` token, which skipped the reveal
    entirely once titles started being generated in the UI language — those step
    two characters at a time instead, so a 12-character zh name reveals in about
    as many steps as a 6-word en one rather than 12.

    A cut is extended to the end of the grapheme cluster it lands in, so a
    frame never shows an incomplete glyph: not a Thai consonant whose tone
    mark has not arrived yet (``แก`` then ``แก้`` — the mark would appear to
    pop onto an already-drawn glyph), and not half of a ZWJ family, flag,
    skin-tone, keycap or accented sequence either. Chinese and Japanese have
    no combining marks, so the combining case only ever fires for Thai.
    """
    words = title.split()
    if len(words) > 1:
        return [" ".join(words[:i]) for i in range(1, len(words))]
    single = title.strip()
    if _unspaced_script_chars(single) < 2 * _TITLE_REVEAL_CHAR_CHUNK:
        return []
    prefixes: list[str] = []
    cut = _TITLE_REVEAL_CHAR_CHUNK
    while cut < len(single):
        end = _grapheme_end(single, cut)
        if end >= len(single):
            break
        prefixes.append(single[:end])
        cut = end + _TITLE_REVEAL_CHAR_CHUNK
    return prefixes


async def _reveal_title(
    state: DashboardState, slot: _ChatSlot, title: str, *, epoch: int | None = None
) -> None:
    """Animate a title in word-by-word so it visibly types out in the sidebar.

    Raw LLM chunk streaming arrives in a sub-second burst (too fast to see), so
    this paces a deterministic reveal instead. Pushes lightweight ``slot_title``
    events (``full=False``); the caller does the final full push. Nothing here
    is persisted — the caller persists the complete title once.

    The reveal pushes each prefix WITHOUT assigning ``slot.title``: it is a
    purely cosmetic WS animation, and leaving ``slot.title`` alone means an
    explicit title (manual rename) that lands mid-reveal is never clobbered by
    an animation frame. When *epoch* is given, the reveal also stops the moment
    ``slot._title_epoch`` moves — an explicit title is landing, so there is
    nothing left to animate — or the moment *slot* is not the one holding its key, so
    a session reopened under the same key never shows this title.
    """
    for prefix in _title_reveal_prefixes(title):
        if epoch is not None and (
            slot._title_epoch != epoch or state._slots.get(slot.key) is not slot
        ):
            return
        state.push_slot_title(slot.key, prefix, full=False)
        await asyncio.sleep(_TITLE_REVEAL_STEP_SECS)


def _validate_title_reply(text: str, *, control_words: tuple[str, ...] = ("SKIP", "KEEP")) -> str:
    """Clean, redact and shape-check an LLM title reply; ``""`` means no title.

    Shared by the initial titling and the refresh so the two paths cannot drift:
    both redact BEFORE anything else touches the reply (a refusal can quote the
    user's own message back — including a credential or exfiltration URL pasted
    into it) and both discard prose-shaped replies rather than persisting a
    sentence as the session name. ``control_words`` are the no-title sentinels.
    BOTH taught words are defaults: the module's own prompts teach the model
    SKIP and KEEP, so a reply of either word means "no title" on every path
    -- an initial reply of KEEP is a confused model, not a session named
    ``KEEP``. See ``_is_verdict_reply`` for how a verdict-plus-reason line is
    told apart from a real title that opens with the word.
    """
    title = _clean_title(text)
    # The verdict is also read without the CJK marks ``_clean_title`` keeps: a
    # restored opening mark ("「SKIP：...」") would hide the verdict word.
    if (
        not title
        or _is_verdict_reply(title, control_words)
        or _is_verdict_reply(without_outer_marks(title), control_words)
    ):
        return ""
    # ``_clean_title`` strips a final period, so the end-of-sentence shape is
    # read from the reply's first line before that strip.
    ends_as_sentence = ends_like_sentence(text.strip().split("\n", 1)[0])
    title, _ = redact_exfiltration_urls(title)
    title, _ = redact_credentials(title)
    if ends_as_sentence or _looks_like_prose(without_outer_marks(title)):
        # The model answered/refused instead of naming (a pasted URL is the
        # common trigger). Treat it as SKIP so the caller uses the fallback
        # title rather than persisting a sentence as the session name.
        logger.info("Title generation returned prose, discarding: %r", title[:120])
        return ""
    # A first cluster longer than the limit gives 0: no title, so the caller
    # uses its fallback rather than a cut inside the cluster.
    return title[: _grapheme_boundary(title, TITLE_MAX_CHARS)]


class _NoTopic(str):
    """The empty title of a SKIP: the model read these rows, and they name no topic yet.

    Equal to the ``""`` of a reply that is no title at all, so only a caller that asks
    (``is _NO_TOPIC``) tells the two apart.
    """


_NO_TOPIC = _NoTopic()


async def _generate_title_via_kiro(
    state: DashboardState,
    messages: list[dict[str, Any]],
    *,
    session_key: str = "",
    memory_gate: bool = True,
    current_title: str = "",
) -> str:
    """Generate a title using the shared background kiro-cli session.

    ``session_key`` names the session this call is charged to, so the spend lands
    in that session's crew log as well as the usage store. It is optional because
    the title's own correctness does not depend on it: a caller that cannot name
    the owner still gets a title, and the crew log simply records nothing.
    ``memory_gate`` is passed to :func:`run_bg_oneliner` unchanged.
    ``current_title`` is the name "Regenerate title" replaces (see
    :func:`_build_title_prompt`).
    """

    # Off-loop: the config reads behind _title_call_settings() are synchronous
    # file IO (see _ui_language + AUTOSDE no-blocking-call-on-event-loop). Both
    # callers of this coroutine — the aiohttp handler and the auto-title
    # background task — run on the gateway's single loop.
    settings = await asyncio.to_thread(_title_call_settings)
    prompt = _build_title_prompt(
        messages,
        ui_language=settings.ui_language,
        instructions=settings.instructions,
        current_title=current_title,
    )
    if not prompt:
        logger.debug("Title generation skipped — no usable messages")
        return ""

    logger.debug("Title generation prompt (%d chars)", len(prompt))
    # Errors propagate: each caller picks its own fallback title.
    text = await run_bg_oneliner(
        state.sessions,
        prompt,
        model=_TITLE_MODEL,
        timeout=_TITLE_TIMEOUT_SECS,
        crew_log_kind="title",
        crew_log_session_key=session_key,
        memory_gate=memory_gate,
        sel_source="chat_title",
    )
    title = _validate_title_reply(text)
    if not title:
        logger.info("Title generation returned SKIP/empty — topic not clear yet")
        return _NO_TOPIC if _is_verdict_reply(_clean_title(text), ("SKIP",)) else ""
    logger.info("Title generated: %r", title[:80])
    return title


async def _generate_refreshed_title(
    state: DashboardState,
    messages: list[dict[str, Any]],
    current_title: str,
    *,
    session_key: str = "",
) -> str:
    """Ask the background session whether *current_title* still fits.

    Returns the replacement title, or ``""`` when the model answered KEEP/SKIP,
    produced prose, or errored — every one of which means "leave the title
    alone". Same ``_bg`` one-liner path, model, redaction and shape validation
    as the initial titling, and the same optional ``session_key`` charging.
    """
    settings = await asyncio.to_thread(_title_call_settings)
    prompt = _build_refresh_prompt(
        messages,
        current_title,
        ui_language=settings.ui_language,
        instructions=settings.instructions,
    )
    if not prompt:
        return ""
    logger.debug("Title refresh prompt (%d chars)", len(prompt))
    text = await run_bg_oneliner(
        state.sessions,
        prompt,
        model=_TITLE_MODEL,
        timeout=_TITLE_TIMEOUT_SECS,
        crew_log_kind="title",
        crew_log_session_key=session_key,
        sel_source="chat_title",
    )
    title = _validate_title_reply(text)
    if not title:
        logger.info("Title refresh returned KEEP/SKIP/empty — keeping current title")
        return ""
    logger.info("Title refreshed: %r", title[:80])
    return title


async def _persist_title(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    still_current: Callable[[], bool] | None = None,
    require_write: bool = False,
    keeps: TranscriptWitness | None = None,
) -> bool:
    """Save the slot title (and its provenance) to the conversation history file.

    ``update_metadata`` -> ``_locked`` (cross-process flock acquire +
    ``os.close``) is blocking-on-loop-prohibited, so the write is dispatched to
    a worker thread rather than run on the event-loop thread where a wedged
    peer could freeze chat/WS/heartbeat.

    ``title_origin`` and ``title_refresh_mark`` are persisted next to ``title``
    (mirroring how ``_titled`` is rehydrated from the presence of ``title``) so
    two invariants survive a reload: a manual rename stays final, and consumed
    refresh milestones are never re-spent — see the rehydration in
    ``chat_persistence`` and ``maybe_refresh_title``.

    Returns ``True`` when the metadata is durable (written, or there is no
    conversation log to write to — in which case there is nothing a restart
    could reload either), ``False`` when the off-thread write failed. Callers
    that must not proceed on a non-durable mark (the refresh's token budget)
    check the result; best-effort callers ignore it. ``still_current`` is the
    caller's slot-identity predicate, checked inside the metadata write lock so
    a write for a slot that has left its key is refused; the app request and
    the auto-title and refresh tasks pass it, other callers leave it unset.
    ``require_write`` answers ``False`` too for a legacy file that starts with a
    message: it has no metadata line, so the write is skipped until a full save.
    ``keeps`` refuses a write that would start the file, or land in another one.

    WRITE-ORDER GUARD: two concurrent persists (a background titler's and a
    manual rename's) race on worker threads, and flock acquisition order is
    unspecified — the stale background write could land LAST on disk, so a
    restart would resurrect the pre-rename title with a refreshable origin.
    Every explicit assignment bumps ``_title_epoch`` synchronously before
    persisting, so this loop re-snapshots and re-writes whenever the epoch
    moved during the off-thread write: the follow-up write carries the
    CURRENT (explicit) values, making the disk state correct regardless of
    which racing write the lock let through last.
    """

    if not state.conversation_log:
        return True
    from kiro_crew.dashboard.chat_persistence import (
        _record_pending_memory_mode,  # circular import: persistence imports channel_slots
    )

    history_key = slot_history_key(slot)
    pending_mode_slot = slot
    current = state._slots.get(slot.key)
    if current is not None and slot_history_key(current) == history_key:
        pending_mode_slot = current
    slot_mode = canonical_memory_mode(getattr(slot, "memory_mode", "persistent"))
    tightening = None
    if is_incognito_transcript(slot_mode):
        try:
            tightening = tighten_replacement_to_restricted_original(state, slot.key, slot)
        except UnknownMemoryStore:
            logger.warning(
                "Slot %s: replacement rebound twice during tightening; writing the tail "
                "under the ratcheted line without tightening the live replacement",
                slot.key,
            )
    while True:
        # A one-element list so the lock-held fold can move the epoch this
        # write is checked against when it re-snapshots the title.
        epoch = [slot._title_epoch]
        fields: dict[str, Any] = {}

        def _snapshot_title_fields() -> None:
            fields["title"] = slot.title
            origin = slot._title_origin
            if origin in _TITLE_ORIGINS:
                fields["title_origin"] = origin
            else:
                fields.pop("title_origin", None)
            if slot._title_refresh_mark:
                fields["title_refresh_mark"] = slot._title_refresh_mark
            else:
                fields.pop("title_refresh_mark", None)
            # Written unconditionally (unlike the mark, which only grows): the flag
            # goes True -> False when the early refresh consumes it, and a stale
            # True on disk would re-arm the early milestone on every restart.
            fields["title_low_signal"] = slot._title_low_signal

        _snapshot_title_fields()
        # An upsert can be the FIRST write of this session's line: the on-send
        # titling attempt runs before the turn-end save and before the periodic
        # flush. A restricted slot's line must never exist without its mode, and
        # a title update on an existing restricted line must not loosen its mode.
        # Fold both values under the transcript lock; a persistent slot still
        # leaves an ordinary line's mode to the transcript save.

        def _fold_memory_mode(metadata: dict) -> bool:
            # App-triggered generation must still own the live slot when the
            # worker obtains the transcript lock, not only when it is queued.
            if still_current is not None and not still_current():
                return False
            # Runs under the transcript lock. If an explicit title landed after
            # this write was snapshotted, write the CURRENT values instead: of
            # two racing writes, the one the lock lets through last then always
            # carries the newest title, so the disk is right even when the
            # loop's corrective re-write below fails.
            if slot._title_epoch != epoch[0]:
                epoch[0] = slot._title_epoch
                _snapshot_title_fields()
            retained_mode = stricter_memory_mode(
                canonical_memory_mode(metadata.get("memory_mode")), slot_mode
            )
            if is_incognito_transcript(retained_mode):
                fields["memory_mode"] = retained_mode
            return True

        try:
            write = state.conversation_log.update_metadata_if
            if keeps is not None:
                write = functools.partial(keeps.update_metadata_if, state.conversation_log)
            persisted = await asyncio.to_thread(
                write,
                history_key,
                fields,
                _fold_memory_mode,
                require_write=require_write,
                after_commit_under_lock=lambda: _record_pending_memory_mode(
                    pending_mode_slot, fields.get("memory_mode", "persistent")
                ),
            )
            if not persisted:
                logger.debug("Failed to persist title for slot %s", slot.key)
                if keeps is None or not keeps.gone:
                    # The title is live but not on disk: the next periodic flush owes it.
                    slot._dirty = True
                await restore_replacement_if_handover_did_not_land(
                    state, slot.key, tightening, history_key
                )
                return False
            apply_pending_slot_memory_mode(state, pending_mode_slot)
            logger.debug("Persisted title %r for slot %s", slot.title, slot.key)
        except Exception:
            logger.debug("Failed to persist title for slot %s", slot.key)
            slot._dirty = True
            await restore_replacement_if_handover_did_not_land(
                state, slot.key, tightening, history_key
            )
            return False
        if slot._title_epoch == epoch[0]:
            return True
        logger.debug("Explicit title landed during persist for slot %s; re-persisting", slot.key)


# An opaque identifier inside a title: a run of six or more digits, as found in
# ticket/issue keys (V2371928461, INC0012345) and in no ordinary topic phrase.
# Short numbers ("port 8080", a 4-digit change id) stay below the bar on
# purpose — a title that NAMES a small number is usually describing its topic,
# not echoing a key.
_TITLE_OPAQUE_ID_RE = re.compile(r"\d{6,}")


# ``dashboard.title_ticket_prefix``: a ticket key in the session's opening
# message leads its AUTO title as ``KEY: summary``. The model's job is unchanged
# (it still writes the 3-6 word summary with no punctuation); the key is copied
# from the user's own text and wrapped on deterministically, so it can be
# neither hallucinated nor mistranscribed.
#
# Two key shapes, matched case-sensitively as whole tokens:
# - a tracker key, ``PROJ-1234``: a 2-10 character upper-case project key
#   starting with a letter, a hyphen, and at least two digits. The two-digit
#   floor keeps ``UTF-8`` and ``GPT-4`` out; standard names with a longer
#   number (``SHA-256``, ``ISO-8601``) still match, which is why the setting is
#   opt-in;
# - a GitHub reference, ``#123``, not preceded by a word character, ``/``,
#   ``&`` or ``#`` (so URL fragments, HTML entities and ``##`` headings are
#   not read as one).
# The first match in the opening message wins.
_TITLE_TRACKER_KEY = r"(?<![A-Za-z0-9_-])[A-Z][A-Z0-9]{1,9}-\d{2,10}(?![A-Za-z0-9_-])"
_TITLE_GITHUB_REF = r"(?<![\w/&#])#\d{1,9}(?!\w)"
_TITLE_TICKET_KEY_RE = re.compile(f"{_TITLE_TRACKER_KEY}|{_TITLE_GITHUB_REF}")
_TITLE_TICKET_SEPARATOR = ": "


def _title_ticket_prefix_enabled() -> bool:
    """Read ``dashboard.title_ticket_prefix``; False on any failure.

    **Call this OFF the event loop**, for the same reason as
    :func:`_ui_language`. A failed read leaves titles exactly as they were
    before the setting existed.
    """
    try:
        return bool(KiroCrewConfig.load().dashboard.title_ticket_prefix)
    except Exception:
        logger.debug("title_ticket_prefix lookup failed; titling without a ticket key")
        return False


def _ticket_key_from_messages(messages: list[dict[str, Any]]) -> str:
    """The first ticket key in the first user message, or ``""``.

    Only the OPENING message is read: it is where a session that exists to work
    one ticket names it, and a key mentioned later in passing must not relabel
    the session. Attachment paths are stripped first, as for the prompt, so a
    key inside an uploaded file's name is not taken for the session's own.
    """
    for m in messages:
        if m.get("role") != "user":
            continue
        text = _title_text(m.get("content", ""), _message_attachment_paths(m))
        match = _TITLE_TICKET_KEY_RE.search(text)
        return match.group(0) if match else ""
    return ""


def _split_ticket_prefix(title: str) -> tuple[str, str]:
    """Split ``KEY: summary`` into ``(KEY, summary)``; ``("", title)`` otherwise."""
    key, sep, summary = title.partition(_TITLE_TICKET_SEPARATOR)
    if sep and summary and _TITLE_TICKET_KEY_RE.fullmatch(key):
        return key, summary
    return "", title


async def _ticket_key_if_enabled(key: str) -> str:
    """*key* when ``dashboard.title_ticket_prefix`` is on, else ``""``.

    The setting is read (one thread hop, off the event loop) only when there is
    a key to apply, so a session that names no ticket costs nothing and its
    titling runs exactly as it did before the setting existed.
    """
    if not key:
        return ""
    return key if await asyncio.to_thread(_title_ticket_prefix_enabled) else ""


def _current_ticket_key(title: str, messages: list[dict[str, Any]]) -> str:
    """The key an existing title leads with, else the opening message's."""
    return _split_ticket_prefix(title)[0] or _ticket_key_from_messages(messages)


def _with_ticket_prefix(summary: str, key: str) -> str:
    """``KEY: summary``, or *summary* unchanged when there is no key to add.

    A summary that already names the key is left alone rather than repeating
    it: the key is visible either way.
    """
    if not key or not summary or key in summary:
        return summary
    return f"{key}{_TITLE_TICKET_SEPARATOR}{summary}"


# The drain records lost provenance, not a restored claim about who sent it.
RESTORED_TURN_META_KEY = "turnProvenanceRestored"


def _is_member_thread(slot: Any) -> bool:
    """Whether *slot* is a crewmate's own DM thread (``mode == "member"``).

    That thread is one long-lived conversation with one crewmate, and the
    sidebar names it after the crewmate, so no background path may produce or
    overwrite a title for it. A session a crewmate opens for its workers is an
    ordinary slot (its mode is not ``member``) and is titled as usual.
    """
    return getattr(slot, "mode", "") == DM_SLOT_MODE


def _counts_as_user_turn(slot: _ChatSlot, message: dict[str, Any]) -> bool:
    """Whether *message* is a turn of the session's own user, for titling.

    A user row an app sent counts only on that app's own slot. On a user's
    session an app reaches through ``permissions.sessionApproval`` it is the
    app's turn, and titling from it would let the app name the user's session.
    A restored queue row has lost that attribution, so it is excluded too,
    rather than trusting a disk stamp as proof of a human turn. A steer the
    person took back is no turn on any slot: the turn never read it.
    """
    if message.get("role") != "user" or is_retracted_steer_row(message):
        return False
    meta = message.get("meta")
    not_user_owned = isinstance(meta, dict) and (
        meta.get(TURN_ACTOR_META_KEY) == "app" or meta.get(RESTORED_TURN_META_KEY) is True
    )
    return not not_user_owned or bool(slot._app)


def _titling_messages(slot: _ChatSlot) -> list[dict[str, Any]]:
    """``slot.messages`` without the turns :func:`_counts_as_user_turn` skips.

    A skipped turn is the user row and every row after it up to the next user
    row that counts, so the reply to an app's turn goes with it. A steer the
    person took back is dropped alone: it sat inside a turn whose reply stays
    with that turn. What the auto-title and its refresh read: the prompt, the
    truncated fallback, the low-signal check and whether the user's turn was
    answered, so an app's text never becomes or seeds the automatic name of a
    session it does not own. The user-initiated regenerate reads every row.
    """
    kept: list[dict[str, Any]] = []
    in_skipped_turn = False
    for m in slot.messages:
        if is_retracted_steer_row(m):
            continue
        if m.get("role") == "user":
            in_skipped_turn = not _counts_as_user_turn(slot, m)
        if not in_skipped_turn:
            kept.append(m)
    return kept


async def _maybe_auto_title(
    state: DashboardState, slot: _ChatSlot, *, on_send: bool = False
) -> None:
    """Background task: attempt to LLM-title a slot.

    Fired on the first message send (it waits for that turn's prompt handoff, so the
    title lands during the first turn without delaying it) and after a response as a
    retry. Idempotent: no-ops once titled or in flight. Untitled slots display as
    "New Session…" via ``_ChatSlot.display_title`` until this lands. If the LLM
    returns SKIP/empty after the assistant has responded (a definitive
    failure), the title falls back to the truncated first message with an
    ellipsis (see ``_fallback_title_from_messages``). A failed call shows the
    same fallback but leaves it unlocked, so a later attempt asks again.

    ``on_send`` is the send-time trigger's (``chat_send``), set when the send
    dispatched its own turn. Once that turn has handed its prompt to the engine
    (``prompt_handoff``), a greeting (``_only_small_talk``) with no reply yet is not
    sent to the model, which would answer SKIP: its fallback shows unlocked at once,
    as after a SKIP, and that turn's chat_done attempt, which never skips, asks with
    the reply in view.
    A send stopped before dispatch, or a turn that ends before its handoff
    (refused, failed to start, stopped while it waited), gets no chat_done
    attempt, so its opener is sent at once.

    Runs for EVERY ``memory_mode``, temporary included. Titling reads only the
    slot's own messages and prompts the shared ``_bg`` session, so it neither
    reads stored memory nor writes any — the two things a temporary session
    actually forbids. The title is persisted the same way for every mode because
    ``_save_slot_to_history`` already writes ``meta_line["title"]`` for temporary slots
    regardless of this path — those sessions keep a transcript on disk for tab recovery.
    """
    await turn_handed_off(slot)
    # Whether the send's turn reached the engine, so that its chat_done attempt
    # follows this one; a turn that ended first gets none (``on_send`` above).
    turn_reached_engine = on_send and slot._handoff_generation == slot._turn_generation
    if _is_member_thread(slot):
        return
    if slot._titled:
        return
    if slot._title_in_flight:
        # Preserve the end-of-turn retry if the on-send attempt is still
        # running. The active attempt will consume it after releasing the guard.
        if any(m.get("role") == "assistant" and m.get("content") for m in slot.messages):
            slot._title_retry_pending = True
        return
    user_count = sum(1 for m in slot.messages if _counts_as_user_turn(slot, m))
    if user_count < 1 or user_count > _TITLE_MAX_ATTEMPTS:
        if user_count > _TITLE_MAX_ATTEMPTS and not slot._titled:
            # Gave up after repeated attempts — fall back to the truncated
            # first message with an ellipsis.
            messages = _titling_messages(slot)
            key = await _ticket_key_if_enabled(_ticket_key_from_messages(messages))
            # A title may have landed during the config hop; it outranks ours.
            if slot._titled or slot._title_in_flight:
                return
            summary = _fallback_title_from_messages(messages, slack=is_slack_slot(slot))
            slot.title = _with_ticket_prefix(summary, key)
            slot._titled = True
            slot._title_origin = _TITLE_ORIGIN_AUTO
            # The fallback is an echo of the first message — flag it so the
            # refresh becomes due immediately rather than at the next milestone.
            slot._title_low_signal = _is_low_signal_title(
                summary, messages, slack=is_slack_slot(slot)
            )
            await _persist_title(state, slot)
            state.push_slot_title(slot.key, slot.title)
        return
    slot._title_in_flight = True
    # Snapshot the explicit-title epoch so a manual rename that lands while we
    # await generation/reveal below is detected — the rename bumps the epoch
    # synchronously, so a moved epoch (or a set ``_titled``) means a
    # higher-precedence title is already in place and this attempt stands down.
    epoch = slot._title_epoch

    def still_current() -> bool:
        return state._slots.get(slot.key) is slot

    messages = _titling_messages(slot)
    attempt_has_assistant = any(m.get("role") == "assistant" and m.get("content") for m in messages)
    logger.info("Auto-title: attempting for slot %s (turn %d)", slot.key, user_count)

    cancelled = False
    ask_folder_model = True
    try:
        # Read before generation, so every write below stays behind the race
        # guard that follows the generation await.
        key = await _ticket_key_if_enabled(_ticket_key_from_messages(messages))
        failed = False
        try:
            if user_rate_limit_pauses_background(state.sessions):
                # Kiro's per-user limit is in force: this call would be throttled
                # too, so take the failed-call path (unlocked) without sending it.
                logger.info("Auto-title: paused under the rate limit for slot %s", slot.key)
                title, failed = "", True
            elif turn_reached_engine and not attempt_has_assistant and _only_small_talk(messages):
                # The model would answer SKIP: show the unlocked fallback now and
                # leave the naming to the chat_done attempt, which sees the reply.
                logger.info("Auto-title: opener is only small talk for slot %s", slot.key)
                title = ""
            else:
                title = await _generate_title_via_kiro(
                    state, messages, session_key=effective_session_key(slot)
                )
        except BackgroundAdmissionRefused as exc:
            # Planned, so no traceback; WARNING because gateway.log drops INFO by default.
            logger.warning("Auto-title: postponed for slot %s: %s", slot.key, exc)
            title, failed = "", True
        except Exception:
            logger.warning("Auto-title: generation failed for slot %s", slot.key, exc_info=True)
            title, failed = "", True
        logger.info("Auto-title: kiro returned %r for slot %s", title, slot.key)
        # RACE GUARD: an explicit title (manual rename / manual generate) may
        # have landed while we awaited generation. Keep it and discard ours.
        # A session closed and reopened under the same key is a NEW slot with
        # its own epoch, so only identity tells it apart.
        if slot._titled or slot._title_epoch != epoch or not still_current():
            logger.info(
                "Auto-title: explicit title landed during generation for slot %s; keeping it",
                slot.key,
            )
            return
        if title:
            # The low-signal test reads the model's own summary: a key this
            # wrapper adds is the user's chosen label, not an echo.
            summary = title
            title = _with_ticket_prefix(summary, key)
            # Animate the title in word-by-word, then finalize with the
            # complete title (full push + persist). The reveal is cosmetic-only
            # (it never assigns ``slot.title``) and stops if the epoch moves.
            await _reveal_title(state, slot, title, epoch=epoch)
            # Re-check after the reveal's awaits for the same reason.
            if slot._titled or slot._title_epoch != epoch or not still_current():
                logger.info(
                    "Auto-title: explicit title landed during reveal for slot %s; keeping it",
                    slot.key,
                )
                return
            slot.title = title
            slot._titled = True
            slot._title_origin = _TITLE_ORIGIN_AUTO
            # A title generated from a link/ticket-key opener can only restate
            # the link; flag it so the background refresh re-examines it as
            # soon as the first turn's transcript names the real topic.
            slot._title_low_signal = _is_low_signal_title(
                summary, messages, slack=is_slack_slot(slot)
            )
            await _persist_title(state, slot, still_current=still_current)
            if not still_current():
                return
            state.push_slot_title(slot.key, title)
        else:
            # SKIP/empty or a failed call: show the truncated fallback now instead
            # of "New Session…". Lock it only on a SKIP after the assistant
            # answered; an on-send SKIP, a greeting not sent, or a failed
            # call (a throttle is no verdict) stays unlocked for the next attempt.
            current = _titling_messages(slot)
            summary = _fallback_title_from_messages(current, slack=is_slack_slot(slot))
            locked = attempt_has_assistant and not failed
            slot.title = _with_ticket_prefix(summary, key)
            slot._titled = locked
            # Set even unlocked: a reload restores any saved title as titled, and
            # without these this echo would come back as a final "user" title
            # the refresh never revisits.
            slot._title_origin = _TITLE_ORIGIN_AUTO
            slot._title_low_signal = _is_low_signal_title(
                summary, current, slack=is_slack_slot(slot)
            )
            if locked and title is _NO_TOPIC:
                # The model found no topic, so none can match a folder to this title.
                ask_folder_model = not _is_plain_fallback(
                    summary, current, slack=is_slack_slot(slot)
                )
                if _skip_settled_early_refresh(slot, summary, messages, user_count):
                    slot._title_refresh_mark = user_count  # due at a later user turn
            await _persist_title(state, slot, still_current=still_current)
            if not still_current():
                return
            state.push_slot_title(slot.key, slot.title)
            logger.info(
                "Auto-title: fell back to truncated message for slot %s (locked=%s)",
                slot.key,
                locked,
            )
    except asyncio.CancelledError:
        cancelled = True
        raise
    except Exception:
        logger.warning("Auto-title failed for slot %s", slot.key, exc_info=True)
    finally:
        slot._title_in_flight = False
        retry_pending = slot._title_retry_pending
        slot._title_retry_pending = False
        if retry_pending and not slot._titled and not cancelled:
            # The retry offers the folder for the title it settles.
            await _maybe_auto_title(state, slot)
        # The slot now has a settled title, so offer a folder for it if it is
        # unfiled. Deliberately here and not at the two title-push sites: this
        # runs for the LLM title AND the definitive truncated fallback, and only
        # once a title is locked in (a fallback that will still be retried leaves
        # ``_titled`` False, so no card is offered on a name about to change).
        elif slot._titled and not cancelled and still_current():
            await _offer_folder(state, slot, ask_model=ask_folder_model)


async def _offer_folder(state: DashboardState, slot: _ChatSlot, *, ask_model: bool = True) -> None:
    """Offer a folder for the title *slot* just got. Never raises but a cancel.

    Awaited rather than spawned. Each caller is already a background task and has
    pushed the title by then, so the wait costs the user nothing — and it keeps the
    suggestion from becoming an unreferenced task the loop may drop.
    """
    try:
        await maybe_suggest_folder(state, slot, ask_model=ask_model)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — never let a suggestion break titling
        logger.debug("Folder suggestion failed for slot %s", slot.key, exc_info=True)


async def title_then_refresh(state: DashboardState, slot: _ChatSlot) -> None:
    """Chain the end-of-turn titling attempt into a refresh check (chat_done).

    When the attempt locks a LOW-SIGNAL title (a URL/ticket-key echo — see
    ``_is_low_signal_title``), the early refresh milestone is already due at
    that same chat_done, and a one-message session gets no later chat_done to
    catch it. For an ordinary title the chained refresh returns without any
    LLM work (not due), and so it does for a plain fallback this attempt's SKIP
    locked with the reply in view: a later chat_done refreshes it
    (``_skip_settled_early_refresh``).

    If the ON-SEND titling attempt (chat_handlers) is still running, wait for
    it to settle first: otherwise ``_maybe_auto_title`` below returns through
    its in-flight guard and ``maybe_refresh_title`` returns through its
    not-titled guard, then the on-send attempt locks the low-signal title
    AFTER both — leaving the echo title unchanged indefinitely.
    ``asyncio.wait`` neither cancels the task nor re-raises its outcome (the
    attempt does its own error handling); a cancelled or failed attempt simply
    leaves the retry below to do the work.
    """
    pending = slot._title_task
    if pending is not None and not pending.done():
        await asyncio.wait([pending])
    await _maybe_auto_title(state, slot)
    # Imported here because chat_title_fork imports this module.
    from kiro_crew.dashboard.chat_title_fork import fork_title_pending, name_queued_fork

    await name_queued_fork(state, slot)
    # A fork that still waits for its first message keeps its fork name: the
    # milestone refresh would name it from the parent's copied turns.
    if fork_title_pending(slot):
        return
    # A slot replaced at its key during the attempt is not refreshed: the
    # refresh's mark write would land on the line its successor shares.
    if state._slots.get(slot.key) is not slot:
        return
    await maybe_refresh_title(state, slot)
    await after_title_check(state, slot)


def _refresh_blocked(slot: _ChatSlot) -> bool:
    """True when a background refresh must not start for ``slot``.

    It needs an AUTO title (a manual rename locks it out) and no attempt already
    in flight.
    """
    return (
        _is_member_thread(slot)
        or not slot._titled
        or slot._title_origin != _TITLE_ORIGIN_AUTO
        or slot._title_in_flight
    )


async def maybe_refresh_title(state: DashboardState, slot: _ChatSlot) -> None:
    """Background task: re-examine an AUTO title as the conversation evolves.

    The initial title is generated from the first message, before the session's
    real task has emerged, so a long session's name often describes its
    opening pleasantry, and a session that fell back to the truncated first
    message keeps that truncation forever. Fired from ``chat_done`` (same
    call site as the initial titling), this re-runs the background ``_bg``
    one-liner at the ``_TITLE_REFRESH_MILESTONES`` user-turn marks, or every
    ``dashboard.title_refresh_every_turns`` user turns when that cadence is
    set, and swaps the sidebar title when the model says the old one no
    longer fits. With ``dashboard.title_refresh_enabled`` off, only the
    low-signal early milestone still fires.

    Token discipline (the whole point of doing this in the background instead
    of exposing a title tool to every chat):

    - Only ``title_origin == "auto"`` titles are ever refreshed. A manual
      rename is final; legacy titles with no stored origin rehydrate as "user"
      and are equally final.
    - Each milestone fires at most ONCE, attempt-counted: a KEEP/SKIP/prose
      reply or an error consumes it (no retries). On the built-in schedule the
      two ordinary milestones plus the low-signal early milestone are at most
      three extra one-liner calls over a session's whole lifetime, and the
      early one only exists for sessions whose title locked as a URL/ticket-key
      echo or as the truncated first-message fallback (see
      ``_is_low_signal_title``). The opt-in cadence has no such cap: it spends
      one call per N user turns, attempt-counted the same way, for as many turns
      as the session holds (see ``_title_refresh_due``).
    - The consumed mark is persisted (``title_refresh_mark``) so a gateway
      restart cannot re-spend it.
    - The prompt is bounded exactly like the initial titling prompt (ten
      200-char lines) and offers a one-token KEEP reply for the common
      nothing-changed case.

    Never raises; concurrent attempts are excluded via ``_title_in_flight``. A
    manual rename landing mid-generation is detected via ``_title_epoch`` and
    the refresh stands down.
    """
    if _refresh_blocked(slot):
        return
    # Count first: the config thread hop below yields to the event loop, and a
    # queued follow-up that lands during it opens the NEXT turn, which this
    # refresh must not count.
    user_count = sum(1 for m in slot.messages if _counts_as_user_turn(slot, m))
    enabled, every = await asyncio.to_thread(_title_refresh_settings)
    # A manual rename or another turn's refresh may also have landed during the
    # hop, and either must stand this attempt down BEFORE it consumes the
    # milestone or spends the call.
    if _refresh_blocked(slot):
        return
    # A low-signal title (URL/ticket-key echo — see _is_low_signal_title) adds
    # the early milestone: the first turn's transcript is the FIRST moment the
    # session's real topic is visible, and a one-message "investigate this
    # link" session never reaches the ordinary milestones at all.
    # With refresh turned off only that early milestone remains.
    milestones = _TITLE_REFRESH_MILESTONES if enabled else ()
    if not enabled:
        every = 0
    # It counts from the mark: a SKIP that judged turn 1 leaves turn 2 due. It waits
    # while the person has only greeted, so a second greeting does not spend it.
    judged = slot._title_refresh_mark
    if slot._title_low_signal and not (judged and _only_small_talk(_titling_messages(slot))):
        milestones = (judged + _TITLE_EARLY_REFRESH_MILESTONE, *milestones)
    # NOTE deliberate under-spend: one attempt consumes EVERY milestone at or
    # below user_count (the mark jumps past them all). A session that first
    # becomes refresh-eligible at turn >= 24 — e.g. rehydrated mid-life — gets
    # ONE refresh, not a catch-up burst. The budget is a ceiling, not a quota.
    if not _title_refresh_due(slot._title_refresh_mark, user_count, every, milestones):
        return
    if user_rate_limit_pauses_background(state.sessions):
        # Unspent: the milestone stays due for the next chat_done after the pause.
        logger.info("Title refresh: paused under the rate limit for slot %s", slot.key)
        return
    slot._title_in_flight = True
    # Consume the milestone up-front: a failed/KEEP attempt must not be retried
    # on the next turn — the budget is per-milestone, not per-success.
    slot._title_refresh_mark = user_count
    # The early milestone is spent with this attempt regardless of outcome —
    # clear the flag so it can never re-arm (and so the cleared state is what
    # ``_persist_title`` writes below).
    slot._title_low_signal = False
    epoch = slot._title_epoch

    def still_current() -> bool:
        return state._slots.get(slot.key) is slot

    logger.info("Title refresh: attempting for slot %s (turn %d)", slot.key, user_count)
    first_name = False
    try:
        # Persist the consumed mark BEFORE the generation await, so neither an
        # error nor a task cancellation (gateway shutdown) can leave the disk
        # on the old mark — a restart must never re-spend this milestone. If
        # the write FAILED the mark is not durable: abort without spending the
        # LLM call, because a restart would reload the old mark and repeat
        # this milestone — the budget only holds if consumption is durable
        # before the spend.
        if not await _persist_title(state, slot):
            logger.warning(
                "Title refresh: consumed milestone not durable for slot %s; " "skipping generation",
                slot.key,
            )
            return
        messages = _titling_messages(slot)
        # A fork keeps its marker in front of whatever name replaces this one;
        # the model judges the name without it.
        marker = FORK_TITLE_MARKER if slot.title.startswith(FORK_TITLE_MARKER) else ""
        base_title = slot.title.removeprefix(marker)
        # The model judges the summary alone, as it wrote it; the key is
        # carried over unchanged, so a long session keeps the label it opened
        # with even after its opening message leaves the window.
        key = await _ticket_key_if_enabled(_current_ticket_key(base_title, messages))
        current_title = base_title
        if key:
            current_title = _split_ticket_prefix(base_title)[1]
        was_fallback = _is_plain_fallback(current_title, messages, slack=is_slack_slot(slot))
        title = await _generate_refreshed_title(
            state, messages, current_title, session_key=effective_session_key(slot)
        )
        if not title:
            # KEEP/SKIP/prose/error — the current title stands.
            return
        title = f"{marker}{_with_ticket_prefix(title, key)}"
        # RACE GUARD: a manual rename landing during generation bumps the epoch
        # and flips the origin to "user" — its title outranks ours, keep it.
        # A session closed and reopened under the same key is a NEW slot with
        # its own epoch, so only identity tells it apart.
        if (
            slot._title_epoch != epoch
            or slot._title_origin != _TITLE_ORIGIN_AUTO
            or not still_current()
        ):
            logger.info(
                "Title refresh: explicit title landed during generation for slot %s; keeping it",
                slot.key,
            )
            return
        if title == slot.title:
            return
        slot.title = title
        await _persist_title(state, slot, still_current=still_current)
        # RE-CHECK after the persist await: a rename landing during the write
        # has already pushed ITS name — pushing our now-stale local ``title``
        # would overwrite it in the sidebar (the disk is already correct via
        # the persist loop; this guards the broadcast). Push the slot's
        # CURRENT title only if no explicit title superseded ours.
        if (
            slot._title_epoch != epoch
            or slot._title_origin != _TITLE_ORIGIN_AUTO
            or not still_current()
        ):
            logger.info(
                "Title refresh: explicit title landed during persist for slot %s; keeping it",
                slot.key,
            )
            return
        state.push_slot_title(slot.key, slot.title)
        first_name = was_fallback
    except asyncio.CancelledError:
        raise
    except BackgroundAdmissionRefused as exc:
        logger.warning("Title refresh: skipped for slot %s: %s", slot.key, exc)
    except Exception:
        logger.warning("Title refresh failed for slot %s", slot.key, exc_info=True)
    finally:
        slot._title_in_flight = False
    if first_name:
        # The SKIP that locked the fallback left the folder question for this name.
        await _offer_folder(state, slot)


def _latest_human_question(slot: _ChatSlot) -> dict[str, Any] | None:
    """The newest user row a PERSON typed into *slot*, when it has titleable text.

    An allowlist, not an exclusion list: only a row carrying
    ``history.HUMAN_TURN_META_KEY`` counts, so an automation envelope (a cron
    report, an auto-nudge, a session_send, a subagent completion), an app's
    turn and a restored queue row can never name the session. Only the newest
    such row is considered: when it has no titleable text the answer is None,
    never an older row, which in a fork would be a question copied from the
    parent.
    """
    for message in reversed(_titling_messages(slot)):
        if message.get("role") != "user":
            continue
        meta = message.get("meta")
        if not (isinstance(meta, dict) and meta.get(HUMAN_TURN_META_KEY) is True):
            continue
        if _title_text(message.get("content", ""), _message_attachment_paths(message)):
            return message
        return None
    return None


async def refresh_forked_title(state: DashboardState, slot: _ChatSlot) -> None:
    """Background task: rename a fork child after the first question sent to it.

    A fork is born titled ``↳ Fork of <parent>``, which names the PARENT's
    topic, and keeps that name until the person sends the child a message.
    That send (``chat_title_fork.schedule_fork_title``, or ``name_queued_fork``
    for a queued send) runs this one pass. Only an AUTO title is touched
    (``_refresh_blocked``): a fork whose parent carried a manual name keeps
    ``↳ Fork of <that name>`` as a final title, and an agent fork given an
    explicit title is "user" too.

    One initial-title generation over the child's newest title window, which
    ends with that message: the copied turns say what a short "yes do that" is
    about, but never start the pass (``_latest_human_question``). The fork
    marker stays in front of the name. The parent is never read or written.

    Bounded: at most ``_FORK_TITLE_MAX_PASSES`` generations, no retry on a
    SKIP or an error, and ``_title_in_flight`` keeps the background refresh off
    the slot meanwhile. A manual rename or a generate-title click landing during
    generation bumps the epoch and wins. A newer question typed into the child
    while a pass generates makes that pass's result stale: it is discarded and
    the next pass names the child from the newer question. With no usable
    question the fork title stays. Never raises.
    """
    if _refresh_blocked(slot):
        return
    question = _latest_human_question(slot)
    if question is None:
        return
    slot._title_in_flight = True
    epoch = slot._title_epoch

    history_key = slot_history_key(slot)

    def still_current() -> bool:
        # A permanent delete unlinks the transcript and then awaits before it
        # removes the slot, so slot identity alone would let the metadata upsert
        # recreate the deleted fork as a title-only line during that window.
        if state._slots.get(slot.key) is not slot:
            return False
        log = state.conversation_log
        return log is None or not log.delete_in_flight(history_key)

    def superseded() -> bool:
        return (
            slot._title_epoch != epoch
            or slot._title_origin != _TITLE_ORIGIN_AUTO
            or not still_current()
        )

    try:
        for _ in range(_FORK_TITLE_MAX_PASSES):
            key = await _ticket_key_if_enabled(_ticket_key_from_messages([question]))
            convo = [m for m in _titling_messages(slot) if m.get("role") in _TITLE_PROMPT_ROLES]
            summary = await _generate_title_via_kiro(
                state, convo[-_TITLE_PROMPT_WINDOW:], session_key=effective_session_key(slot)
            )
            if superseded():
                logger.info(
                    "Fork title: explicit title landed during generation for slot %s; keeping it",
                    slot.key,
                )
                return
            newest = _latest_human_question(slot)
            if newest is not question:
                # The user asked something new in the child meanwhile; a name
                # for the question it branched at would already be stale.
                if newest is None:
                    return
                question = newest
                continue
            if not summary:
                return
            title = f"{FORK_TITLE_MARKER}{_with_ticket_prefix(summary, key)}"
            if title == slot.title:
                return
            prior = (slot.title, slot._title_low_signal, slot._title_refresh_mark)
            slot.title = title
            slot._title_low_signal = False
            # This pass names the session for where it stands now, so the
            # refresh milestones the copied turns already crossed are spent,
            # exactly as one ``maybe_refresh_title`` attempt spends them.
            user_count = sum(1 for m in slot.messages if _counts_as_user_turn(slot, m))
            slot._title_refresh_mark = max(slot._title_refresh_mark, user_count)
            durable = await _persist_title(state, slot, still_current=still_current)
            if superseded():
                return
            if not durable:
                # Persist before publish: a reload would restore the inherited
                # title and the old mark, so memory must not run ahead of disk.
                slot.title, slot._title_low_signal, slot._title_refresh_mark = prior
                logger.warning(
                    "Fork title: rename not durable for slot %s; keeping the fork title",
                    slot.key,
                )
                return
            state.push_slot_title(slot.key, slot.title)
            logger.info("Fork title: renamed slot %s to %r", slot.key, title[:80])
            return
    except asyncio.CancelledError:
        raise
    except BackgroundAdmissionRefused as exc:
        logger.warning("Fork title: skipped for slot %s: %s", slot.key, exc)
    except Exception:
        logger.warning("Fork title refresh failed for slot %s", slot.key, exc_info=True)
    finally:
        slot._title_in_flight = False


def name_member_thread(state: DashboardState, slot: Any, name: str) -> bool:
    """Give a crewmate's own DM thread its crewmate's name as a final title.

    A member thread is never titled by the background paths (``_is_member_thread``),
    so without this it would have no stored title at all and every surface that
    reads the title (header, tab title, command palette, history) would fall back
    to the slot key. The origin is ``member``: the refresh is locked out like for a
    rename, but this function may replace the title again, so a thread follows its
    crewmate's display name the next time it is opened.

    A title a person set (origin ``user``, whatever its text) is kept, and so is one the
    thread's own agent set at a person's request (``agent``). An untitled thread, a
    generated (``auto``) one and an earlier stored name take the name. It runs each time
    the thread is opened, and it does not persist: a write here would create a history
    line for a thread that has no turn yet, so the new title reaches disk with the slot's
    next save. Returns whether the title changed.
    """
    # A display name is config text: redact it like every other title before it is
    # stored or broadcast (the roster masks a credential-shaped name the same way).
    name, _ = redact_exfiltration_urls((name or "").strip()[:200])
    name, _ = redact_credentials(name)
    if not name:
        return False
    if slot._titled and slot._title_origin in (_TITLE_ORIGIN_USER, _TITLE_ORIGIN_AGENT):
        return False
    if slot._titled and slot._title_origin == _TITLE_ORIGIN_MEMBER and slot.title == name:
        return False
    slot.title = name
    slot._titled = True
    slot._title_origin = _TITLE_ORIGIN_MEMBER
    slot._title_low_signal = False
    slot._title_epoch += 1
    state.push_slot_title(slot.key, slot.title, full=False)
    state.push_slot_patch(slot.key, ("title",))
    return True


# The explicit-title routes and helpers (a person's rename and "Regenerate title") live in
# ``chat_title_explicit``, and the fallback title with the checks that weigh a model call
# against it in ``chat_title_fallback``. ``_facade_compose.compose`` runs them on THIS module's
# globals, so a patch of ``chat_title.<name>`` reaches them and each reports this module as its
# ``__module__``. Run once, after this body has bound every name.
from kiro_crew._facade_compose import compose as _facade_compose  # noqa: E402
from kiro_crew.dashboard import chat_title_explicit as _owner_explicit  # noqa: E402
from kiro_crew.dashboard import chat_title_fallback as _owner_fallback  # noqa: E402
from kiro_crew.dashboard.chat_title_explicit import (  # noqa: E402,F401
    api_chat_slot_generate_title,
    api_chat_slot_rename,
    apply_manual_title,
    apply_regenerated_title,
    generate_manual_title,
)
from kiro_crew.dashboard.chat_title_fallback import (  # noqa: E402,F401
    _echoes_link_or_id,
    _fallback_title_from_messages,
    _is_low_signal_title,
    _is_plain_fallback,
    _only_small_talk,
    _skip_settled_early_refresh,
)

_facade_compose(globals(), (_owner_explicit, _owner_fallback))
