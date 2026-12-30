"""Contextual prompt suggestions — pre-computed via background LLM."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew import github_runner
from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background
from kiro_crew.background_failure_log import log_background_failure
from kiro_crew.config.paths import data_home, run_with_data_home
from kiro_crew.context import ContextBuilder, normalize_ui_language_tag
from kiro_crew.context_assembly.markers import neutralize_untrusted_text
from kiro_crew.dashboard.chat_title import _ui_language
from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
from kiro_crew.dashboard.owner_identity import is_owner_dashboard_request
from kiro_crew.edition_locks import preview_on
from kiro_crew.history import TranscriptWithheld, is_incognito_transcript
from kiro_crew.history_archive_tail import ArchivedRowsUnreadable
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE
from kiro_crew.milestones import no_message_sent_yet
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

# Regenerate suggestions every 30 minutes
_REFRESH_INTERVAL_SECS = 30 * 60

# The fixed vocabulary the dashboard maps to an icon. Anything else the model
# returns collapses to "general", so a new kind is a change here AND in the
# welcome view's icon map.
SUGGESTION_KINDS = ("code", "review", "ops", "tasks", "write", "research", "schedule", "general")
_DEFAULT_KIND = "general"
# Card texts remembered as offered: the six cards of the last four sets.
_OFFERED_MEMORY = 6 * 4

Suggestion = dict[str, str]

_PROMPT_TEMPLATE = """\
You are generating contextual prompt suggestions for a developer assistant dashboard.

Based on the user's current context below, generate 4-6 short, actionable prompt suggestions \
that the user might want to ask right now. Each suggestion should be a single sentence \
(under 60 characters) that the user can click to start a conversation.

{language}

Consider:
- What they were working on recently (projects, sessions)
- Their preferences and habits
- Time of day and day of week
- Pending tasks or follow-ups implied by recent activity

Current context:
---
{context}
---

Tag each suggestion with exactly one kind from this list:
code (write or change code), review (review a PR or changes), ops (pipelines, builds, \
deploys, alarms), tasks (tickets, todos, triage), write (docs, notes, messages), \
research (search, investigate, explain), schedule (reminders, recurring jobs), \
general (anything else).

Respond with ONLY a JSON array of objects with "text" and "kind" keys. No explanation, \
no markdown fences.
Example: [{"text": "Continue refactoring auth module", "kind": "code"}, \
{"text": "Review yesterday's changes", "kind": "review"}, \
{"text": "Draft the release notes", "kind": "write"}]
"""

# Filled into the ``{language}`` slot when the UI language is known: the one saved
# in Settings, else the one the asking page shows (``_card_language``). The cards sit under a heading and a refresh link rendered in the UI
# language, so the cards are UI chrome too: they follow that tag, not
# the conversation, exactly as chat titles do (``chat_title_prompt._TITLE_LANGUAGE_TEMPLATE``).
# The raw BCP-47 tag is injected for the reason ``context._build_ui_language_section``
# gives: the frontend's SUPPORTED_LANGUAGES registry is the one list of languages.
_LANGUAGE_TEMPLATE = (
    'LANGUAGE: Write every suggestion\'s "text" in the language of BCP-47 tag {lang}. '
    "That is the language the dashboard around the suggestions is rendered in, so the "
    "text must be in it even when the context below is in another language. Keep code, "
    'identifiers, paths, and product names verbatim. The "kind" value always stays one '
    "of the fixed English tags listed below."
)

# Filled in when no UI language is saved and the request names none the dashboard
# ships: the best available signal is then the user's own preferences and messages.
_LANGUAGE_INFERRED = (
    'LANGUAGE: Write every suggestion\'s "text" in the language the user writes and '
    "prefers: a preferred/response language stated in the context below, else the "
    'language of the user\'s recent messages. The "kind" value always stays one of the '
    "fixed English tags listed below."
)


def _build_prompt(context: str, ui_language: str) -> str:
    """Render the suggestions prompt for ``context`` in ``ui_language``.

    ``ui_language`` is a validated tag from :func:`_card_language`; ``""`` keeps
    the inference wording. The language line is filled first, so a context that
    quotes the ``{language}`` slot cannot steer it.
    """
    language = _LANGUAGE_TEMPLATE.format(lang=ui_language) if ui_language else _LANGUAGE_INFERRED
    return _PROMPT_TEMPLATE.replace("{language}", language).replace("{context}", context)


def _card_language(page_language: str) -> str:
    """The tag the cards are written in, or ``""`` when it is unknown. Blocking.

    The language saved in Settings wins. With none saved the page follows its
    browser, so its ``X-UI-Lang`` (*page_language*) is used, for this request only.
    Both pass the same gate, so client text never reaches the prompt.
    """
    return _ui_language() or normalize_ui_language_tag(page_language, source="X-UI-Lang")


@dataclass
class SuggestionsCache:
    """Holds pre-computed suggestions with a timestamp."""

    suggestions: list[Suggestion] = field(default_factory=list)
    generated_at: float = 0.0
    # The UI language tag the cached set was generated for. A request whose
    # current tag differs regenerates instead of serving the old language's
    # cards for the rest of the refresh interval.
    language: str = ""
    # The last set written for each UI language, with its time. With no language
    # saved, two browsers can show two languages: each gets its own set back
    # (``_view``) instead of having the other's rewritten on every read. One entry
    # per shipped tag and one for "" at most: ``_card_language`` lets no other through.
    written: dict[str, tuple[list[Suggestion], float]] = field(default_factory=dict)
    # Card texts offered by recent sets, newest last. A browser keeps showing a
    # set until its next poll, so a card sent after a refresh replaced it must
    # still read as the model's own text. shortcut: held in memory only, so a
    # gateway restart forgets the cards offered before it; mark card sends in the
    # transcript if cards still return after a restart.
    offered: deque[str] = field(default_factory=lambda: deque(maxlen=_OFFERED_MEMORY))
    # LoopBoundLock, not asyncio.Lock: the cache is stored on the
    # long-lived DashboardState, which outlives any single event loop.
    _lock: LoopBoundLock = field(default_factory=LoopBoundLock, repr=False)
    _task: asyncio.Task | None = field(default=None, repr=False)  # type: ignore[type-arg]


# Characters of recent history a suggestions or tips prompt carries.
RECENT_HISTORY_BUDGET = 4000
# Characters kept of each user message and closing reply in the session lines.
_EXCERPT_CHARS = 150
_DAY_START = re.compile(r"\n+(?=# \d{4}-\d{2}-\d{2})")
_ENTRY_START = re.compile(r"\n+(?=#### \d{2}:\d{2})")


def recent_history_excerpt(history: str) -> str:
    """``history`` cut to ``RECENT_HISTORY_BUDGET`` characters, keeping its newest entries.

    ``read_recent_history`` lists the newest day first but each day's
    ``#### HH:MM`` entries oldest first, so a plain prefix keeps the start of
    the newest day and drops what was written last, which is where a note that
    a task is done usually sits. Each day's entries are put newest first, so the
    cut drops the oldest instead.
    """
    days: list[str] = []
    for day in _DAY_START.split(history):
        head, *entries = _ENTRY_START.split(day)
        days.append("\n\n".join([head, *reversed(entries)]))
    return "\n\n".join(days)[:RECENT_HISTORY_BUDGET]


def _exchange_lines(messages: list[dict], offered: set[str]) -> list[str]:
    """The last three exchanges of ``messages``: each user message and its reply.

    The reply is the last assistant message before the next user message, so a
    question the chat settled reads as settled; a user message with no reply
    yet stands alone. A user message whose text is a card the welcome screen
    offered is the model's own suggestion sent back, so only its reply is kept.
    """
    exchanges: list[tuple[str | None, str]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, str) or not content:
            continue
        if message.get("role") == "user":
            asked = None if content.strip() in offered else content[:_EXCERPT_CHARS]
            exchanges.append((asked, ""))
        elif message.get("role") == "assistant" and exchanges:
            # A reply can quote web or tool text, so it loses forged prompt markers.
            reply = neutralize_untrusted_text(content[:_EXCERPT_CHARS])
            exchanges[-1] = (exchanges[-1][0], reply)
    lines: list[str] = []
    for asked, reply in exchanges[-3:]:
        if asked is not None:
            lines.append(f"  - User: {asked}")
        if reply:
            lines.append(f"  - Assistant: {reply}")
    return lines


def _build_context(state: DashboardState) -> str:
    """Assemble context for the suggestions prompt from memory and recent activity."""
    parts: list[str] = []

    # Active workspace memory
    try:
        # The GLOBAL store by name, not by omission. This surface summarizes the
        # operator's own memory for a dashboard panel, so it stays on the v1
        # path deliberately rather than inheriting whichever crew spoke last.
        memory = ContextBuilder.get_memory_for(memory_store=DEFAULT_MEMORY_STORE)
        prefs = memory.read_preferences()
        if prefs and prefs.strip() != "# User Preferences\n\n<!-- Learned from conversations -->":
            parts.append(f"## User Preferences\n{prefs[:2000]}")

        projects = memory.read_projects()
        if projects and projects.strip() != "# Active Projects\n\n<!-- Current work context -->":
            parts.append(f"## Active Projects\n{projects[:3000]}")

        # Recent history (last 2 days)
        recent_history = memory.read_recent_history(days=2)
        if recent_history:
            parts.append(
                f"## Recent Activity (newest first)\n{recent_history_excerpt(recent_history)}"
            )
    except Exception:
        logger.debug("Failed to read memory for suggestions", exc_info=True)

    # Recent session titles and last exchanges
    try:
        if state.conversation_log:
            # A card sent unchanged is the model's own text, not a user request.
            # A kept set can be served again after newer ones pushed it out of `offered`.
            cache = get_suggestions_cache(state)
            kept = [s["text"].strip() for cards, _ in list(cache.written.values()) for s in cards]
            offered = {*cache.offered, *kept}
            sessions = state.conversation_log.list_sessions_indexed()
            if sessions:
                session_parts: list[str] = []
                for s in sessions[:5]:
                    # A restricted transcript is on disk for the user to reopen,
                    # never for a model to read: its rows must not ground a prompt
                    # (mirrors chat_folder_suggest._folder_sample_titles).
                    if is_incognito_transcript(s.get("memory_mode")):
                        continue
                    title = s.get("title", "")
                    key = s.get("key", "")
                    if not key:
                        continue
                    line = f"- **{title or key}**"
                    try:
                        # Through the derivation seam: the listing row above is a
                        # snapshot, and a writer can tighten the line between it
                        # and the rows; the seam validates the line with the rows
                        # under one lock and raises TranscriptWithheld (caught
                        # with everything else below: the session is skipped).
                        try:
                            recent = state.conversation_log.derive_recent(key, max_messages=6)
                        except ArchivedRowsUnreadable as exc:
                            recent = exc.rows
                        exchange_lines = _exchange_lines(recent, offered)
                        if exchange_lines:
                            line += "\n" + "\n".join(exchange_lines)
                    except TranscriptWithheld:
                        # Tightened since the listing: the whole session goes,
                        # title included, exactly as the listing filter above
                        # would have dropped it had the line been restricted then.
                        continue
                    except Exception:
                        # Unreadable messages: the session is listed by its title or key alone.
                        pass
                    session_parts.append(line)
                if session_parts:
                    parts.append("## Recent Sessions\n" + "\n".join(session_parts))
    except Exception:
        logger.debug("Failed to read sessions for suggestions", exc_info=True)

    # Cron jobs (what's scheduled)
    try:
        from kiro_crew.dashboard.stale_wake import is_stale_wake_job

        # Not the gateway's own job, which no schedule list shows: a card about it
        # names something the person never made.
        cron_jobs = [j for j in state.crons.list_jobs() if not is_stale_wake_job(j)]
        if cron_jobs:
            cron_names = [f"- {j.name}" for j in cron_jobs[:5]]
            parts.append("## Active Cron Jobs\n" + "\n".join(cron_names))
    except Exception:
        logger.debug("Failed to read crons for suggestions", exc_info=True)

    # Time context
    now = datetime.now()
    parts.append(f"## Current Time\n{now.strftime('%A, %B %d %Y at %H:%M')}")

    return "\n\n".join(parts)


def _coerce_suggestion(item: object) -> Suggestion | None:
    """One parsed item -> {text, kind}; a bare string (older prompt shape) is kind general."""
    if isinstance(item, str):
        text, kind = item, _DEFAULT_KIND
    elif isinstance(item, dict) and isinstance(item.get("text"), str):
        text = item["text"]
        raw_kind = item.get("kind")
        kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else _DEFAULT_KIND
    else:
        return None
    text = text.strip()
    if not text or len(text) > 80:
        return None
    return {"text": text, "kind": kind if kind in SUGGESTION_KINDS else _DEFAULT_KIND}


def _strip_markdown_fence(text: str) -> str:
    if not text.startswith("```"):
        return text
    lines = text.split("\n")
    return "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:]).strip()


def _parse_suggestions(text: str) -> list[Suggestion]:
    """Parse LLM response into a list of {text, kind} suggestions."""
    text = _strip_markdown_fence(text.strip())

    try:
        result = json.loads(text)
        if isinstance(result, list):
            parsed = [s for s in (_coerce_suggestion(item) for item in result) if s]
            return parsed[:6]
    except (json.JSONDecodeError, TypeError):
        pass

    logger.warning("Failed to parse suggestions response: %s", text[:200])
    return []


def _redact_suggestions(suggestions: list[Suggestion]) -> list[Suggestion]:
    """Apply security redaction to each suggestion's text."""
    result: list[Suggestion] = []
    for s in suggestions:
        text, _ = redact_exfiltration_urls(s["text"])
        text, _ = redact_credentials(text)
        result.append({"text": text, "kind": s["kind"]})
    return result


async def generate_suggestions(state: DashboardState, *, ui_language: str) -> list[Suggestion]:
    """Generate suggestions in ``ui_language`` using the background kiro-cli session.

    Returns ``[]`` when nothing is generated (too little context, a failed call,
    an unusable reply). The welcome screen answers an empty list with its own
    catalog-localized cards, so no fixed English set reaches another language.
    """
    # _build_context() calls list_sessions() + recent() — O(all sessions) disk IO.
    # Offload to keep the event loop responsive (same pattern as the offload
    # sites in sessions.py).
    context = await asyncio.to_thread(_build_context, state)
    if not context or len(context) < 50:
        logger.debug("Insufficient context for suggestions; sending none")
        return []

    prompt = _build_prompt(context, ui_language)

    # run_bg_oneliner owns the shared background-session skeleton (acquire _bg,
    # reject + SEL-audit any tool call, drive the event loop, destroy in finally)
    # and its reactive rejected-model fallback — so a partition that does not
    # serve "auto" (e.g. GovCloud) retries once with an advertised model instead
    # of failing permanently. Best-effort: on any error send no suggestions
    # rather than surfacing it.
    try:
        text = await run_bg_oneliner(state.sessions, prompt, sel_source="suggestions", timeout=60)
    except Exception as exc:
        log_background_failure(logger, "Suggestions generation failed", exc)
        return []

    suggestions = _parse_suggestions(text)
    if suggestions:
        suggestions = _redact_suggestions(suggestions)
        logger.info("Generated %d suggestions", len(suggestions))
        return suggestions

    return []


def _view(cache: SuggestionsCache, language: str) -> SuggestionsCache:
    """A copy of ``cache`` for one request: the last set in ``language``, else the current one.

    A copy, so a read never changes what another request is answering with. The set
    is returned at any age: an old one shows until its replacement is written.
    """
    view = copy.copy(cache)
    if cache.language != language and language in cache.written:
        view.suggestions, view.generated_at = cache.written[language]
        view.language = language
    return view


async def refresh_suggestions(
    state: DashboardState, cache: SuggestionsCache, *, page_language: str = ""
) -> None:
    """Background task: regenerate suggestions, in ``_card_language(page_language)``.

    Not while Kiro's per-user rate limit is in force: the cache is left as it is
    (a failed call would hold an empty set for the whole interval), so the welcome
    screen keeps the cached set or its own cards, and the next request asks again.
    """
    if user_rate_limit_pauses_background(state.sessions):
        return
    async with cache._lock:
        try:
            language = await asyncio.to_thread(_card_language, page_language)
            suggestions = await generate_suggestions(state, ui_language=language)
            cache.suggestions = suggestions
            cache.offered.extend(s["text"].strip() for s in suggestions)
            cache.generated_at = time.time()
            cache.language = language
            cache.written[language] = (suggestions, cache.generated_at)
        except Exception as exc:
            log_background_failure(logger, "Suggestions generation failed", exc)


async def maybe_refresh(
    state: DashboardState,
    cache: SuggestionsCache,
    *,
    language: str,
    page_language: str = "",
) -> None:
    """Trigger a background refresh if the set for ``language`` is stale or missing.

    A language switch takes this background path too, never the blocking one:
    the request keeps the cached set, and a slow generation finishes on its own
    instead of being cut off and retried by every page view.
    """
    view = _view(cache, language)
    if view.language == language and time.time() - view.generated_at < _REFRESH_INTERVAL_SECS:
        return
    # A started task that has not reached the lock yet counts as running too.
    if cache._lock.locked() or (cache._task is not None and not cache._task.done()):
        return

    # Fire and forget
    task = asyncio.create_task(refresh_suggestions(state, cache, page_language=page_language))
    cache._task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def get_suggestions_cache(state: DashboardState) -> SuggestionsCache:
    """Get or create the suggestions cache on the state object."""
    if not hasattr(state, "_suggestions_cache"):
        state._suggestions_cache = SuggestionsCache()  # type: ignore[attr-defined]
    return state._suggestions_cache  # type: ignore[attr-defined]


# ── HTTP Handler ──


def _first_session() -> bool:
    """Whether the ``first_run_cards`` preview is on and no message was sent yet. Blocking."""
    return preview_on("first_run_cards") and no_message_sent_yet()


#: Most seconds the answer waits for the whole GitHub check. The start screen draws
#: its cards after one second without an answer.
_GITHUB_WAIT_SECS = 0.7


# Not `git_gateway.login_status`: it asks which sign-in may be lent, so it takes only a
# protected install and says no to a GitHub CLI from Homebrew. Nor Slack's
# `_gh_signed_in`: it keeps its answer for minutes, so a new sign-in would not show.
def _github_signed_in() -> bool:
    """Whether the GitHub CLI that agents here run is signed in. Blocking.

    False too when it can't be told in time, and under the strict sandbox, where an
    agent can't use that sign-in.
    """
    # Deferred: the gateway imports this module at its start, and that must not load
    # the remote-session code for a check that only the start screen makes.
    from kiro_crew.remote_session.git_gateway import gateway_logins_lent

    if not (preview_on("first_run_cards") and gateway_logins_lent()):
        return False
    try:
        gh = github_runner.resolve_gh(cache=False)
        # Asks as the active account alone: `gh auth status` fails too when another
        # stored account's sign-in has expired.
        done = github_runner.run_gh(
            [gh, "api", "user", "--hostname", "github.com", "--silent"],
            timeout=_GITHUB_WAIT_SECS,
            audit_caller="core:suggestions",
            audit_source="dashboard",
        )
    except (github_runner.SetupError, OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


async def api_suggestions(request: web.Request) -> web.Response:
    """GET /api/suggestions — return pre-computed contextual suggestions.

    Query params:
        force=1  — force a fresh generation (ignores cache age)

    The ``X-UI-Lang`` header is the language the page shows (``_card_language``).

    In the first session (``_first_session``) nothing is generated, ``force`` included.
    """
    state: DashboardState = request.app["state"]
    cache = get_suggestions_cache(state)
    force = request.query.get("force") == "1"
    page_language = request.headers.get("X-UI-Lang", "")
    # A set generated for another UI language is stale whatever its age.
    current = await asyncio.to_thread(_card_language, page_language)
    # A first or forced generation is waited for below, and the language can
    # change during that wait: then it is read again for the answer, as after the
    # GitHub check. Without that check a cached set is answered with no wait, before
    # the refresh it starts can replace it.
    waits = force or cache.generated_at == 0

    if await asyncio.to_thread(_first_session):
        # No set is written or served: the start screen draws its first-run cards.
        cache = SuggestionsCache()
    elif force:
        try:
            await asyncio.wait_for(
                refresh_suggestions(state, cache, page_language=page_language), timeout=45
            )
        except (asyncio.TimeoutError, Exception):
            pass
    elif cache.generated_at == 0:
        # Never generated yet — wait for result
        if cache._lock.locked() and cache._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(cache._task), timeout=45)
            except (asyncio.TimeoutError, Exception):
                pass
        if cache.generated_at == 0 and not cache._lock.locked():
            try:
                await asyncio.wait_for(
                    refresh_suggestions(state, cache, page_language=page_language), timeout=45
                )
            except (asyncio.TimeoutError, Exception):
                pass
    else:
        await maybe_refresh(state, cache, language=current, page_language=page_language)

    if waits:
        current = await asyncio.to_thread(_card_language, page_language)
    # Taken once: a refresh or another page's read from here on is for the next answer.
    cache = _view(cache, current)
    signed_in = False
    # Asked only while the code card can show: it fills up to three cards, and the page
    # holds back a set for another language. A set of three from which the page leaves
    # out a command keeps "Connect", which works too: that filter is the page's own.
    can_show = len(cache.suggestions) < 3 or cache.language != current
    # The host's sign-in is for who may read it elsewhere: the owner gate's callers,
    # and never a pane relayed from another Crew.
    if can_show and is_owner_dashboard_request(request) and not relayed_by_pane(request):
        try:
            # The thread can outlive this request, so its data home is resolved here.
            signed_in = await asyncio.wait_for(
                asyncio.to_thread(run_with_data_home, data_home(), _github_signed_in),
                timeout=_GITHUB_WAIT_SECS,
            )
        except asyncio.TimeoutError:
            pass  # the thread ends on its own; the suggestions go out without it
        current = await asyncio.to_thread(_card_language, page_language)
    changed = bool(cache.generated_at) and cache.language != current
    # After a change in Settings the old set shows until the new one is written. With
    # no language saved it is another browser's, so the page draws its own cards.
    others = changed and not await asyncio.to_thread(_ui_language)
    return web.json_response(
        {
            "suggestions": [] if others else cache.suggestions,
            "generated_at": cache.generated_at,
            # The tag the set was written for ("" when none was known); a set that
            # was never written is for the language of this request. The first-run cards
            # hold back a set written for another language than their page's.
            "language": cache.language if cache.generated_at else current,
            "language_changed": changed,
            "github_signed_in": signed_in,
            "stale": (
                changed or (time.time() - cache.generated_at) > _REFRESH_INTERVAL_SECS
                if cache.generated_at
                else True
            ),
        }
    )
