"""Find the session the person half remembers, for ``sessions_find``.

Two signals, over the roster :func:`desktop_agent_sessions.read_roster` answers and
nothing else:

* the words of the ask against each session's title, cached summary, folder and
  tags (:mod:`desktop_agent_sessions_words`, every script), each field weighted;
* the dashboard's own content search (``history_reads._search_excluding_incognito``,
  the ``GET /api/sessions/search`` arm that judges every row under the transcript
  lock and leaves out incognito and temporary sessions), narrowed to the roster
  (:func:`_roster_scope`) before its scan window is counted. So the find never reaches
  past the sidebar, and no closed or left-out transcript takes the window's places. It
  runs the meaning leg too when ``session.semantic_search`` is on.

Every session of the roster is matched, on its whole texts. Only the reads that cost a
file have a limit (``desktop_agent_sessions.SUMMARY_READS`` and the search's own scan
window), and what a limit or a fault left unread is counted in ``say`` and ``hint``.

The top :data:`FIND_MAX_MATCHES` come back, with a short reason when the title does not
show the match, and ``more`` counts the rest. A snippet is
redacted as the search route redacts it, then cut like every other text this tool
answers. ``Found`` is said of a session whose title has the ask whole
(``desktop_agent_sessions_words.is_whole``) and such a one is first; any other is the
``Nearest``. Only open sessions are searched: when no title has the ask, the answer carries a ``hint`` that names ``search_chat_history`` for a
closed chat. A content search that fails leaves the field match standing and
says so. Both signals run off the event loop, each in a worker thread
(:func:`_scored`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.dashboard.desktop_agent_sessions import (
    SUMMARY_MAX_CHARS,
    Entry,
    Roster,
    clean_text,
    cut,
    newest_first,
    open_files,
    shared_stores,
)
from kiro_crew.dashboard.desktop_agent_sessions_words import (
    Search,
    Seen,
    Word,
    ask_words,
    is_whole,
    match_text,
    searches,
)
from kiro_crew.mcp_tools.catalog.desktop_sessions import NO_TITLE_WORDS

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_search import SearchRows
    from kiro_crew.search_folder_scope import FolderScope

logger = logging.getLogger(__name__)

FIND_MAX_MATCHES: Final = 5
#: The most words of an ask that are matched; the ``hint`` says when it had more.
QUERY_MAX_TOKENS: Final = 12
#: The content search rows read per query, each a transcript read. A lower one would add
#: next to nothing to its session's score; ``say`` says "at least" once they are full.
CONTENT_ROWS: Final = 20
#: The single words searched on their own when the whole ask finds too little. The rest,
#: short ones too, are searched only while no session matched at all.
_WORD_SEARCHES: Final = 3

#: How much of the ask the line of a miss repeats.
_SAID_QUERY_CHARS: Final = 60

_FIELD_WEIGHTS: Final = {"title": 3.0, "summary": 2.0, "folder": 2.0, "tag": 2.0}
_CONTENT_WEIGHT: Final = 3.0
_MEANING_WEIGHT: Final = 2.0
_WORD_WEIGHT: Final = 1.0
#: What a chat is worth whose excerpt shows no word of the ask, such as ``v20`` for ``v2``;
#: each word it shows adds to that.
_CLOSE_SHARE: Final = 0.5

#: Said beside no match or weak ones: a closed chat is no roster session.
OLDER_CHATS_HINT: Final = (
    "Only the person's open sessions were searched. For a closed or older chat, call "
    "search_chat_history before you say there is none."
)

#: How long an answer waits for its reads: the summaries, then the chats' text. The first search of a large history that
#: no index holds yet reads every chat, which can take longer than the tool waits (30 s).
CONTENT_WAIT_S: Final = 15.0
#: Said when it was not waited for: the search goes on, so a second find is faster.
LATE_HINT: Final = (
    "The search of the chats did not finish in time, so only titles, summaries, folders and "
    "tags were matched. If none of these is the session, tell the person, and call "
    "sessions_find again in a minute."
)
#: Said beside what was not read: a miss is then not proof that there is none.
UNREAD_HINT: Final = (
    "The session may be among these: ask the person for a word of its title, folder or tags."
)

#: Said of a chat's text: the search looks inside words (``port`` in ``report``).
CHAT_REASON: Final = "The chat has text close to it."
#: How a reason opens, by the field that matched best. The title has none: it shows its
#: own match.
_REASON_FIELDS: Final = {
    "summary": "Its summary has",
    "folder": "Its folder name has",
    "tag": "Its tag has",
}


def _and_list(words: tuple[str, ...]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return " and ".join(filter(None, (", ".join(words[:-1]), words[-1])))


@dataclass
class _Score:
    entry: Entry
    total: float = 0.0
    best_field: str = ""
    best_field_score: float = 0.0
    best_words: tuple[str, ...] = ()
    content: float = 0.0
    content_kind: str = ""
    snippet: str = ""
    #: Its title has the ask (``desktop_agent_sessions_words.is_whole``).
    whole: bool = False

    def note_field(self, field: str, score: float, words: tuple[str, ...]) -> None:
        self.total += score
        if score > self.best_field_score:
            self.best_field, self.best_field_score, self.best_words = field, score, words

    def note_content(self, score: float, kind: str, snippet: str) -> None:
        self.total += score
        if score > self.content:
            self.content, self.content_kind = score, kind
            if snippet:
                self.snippet = snippet

    def reason(self) -> str:
        """Why it matched, in a sentence, or ``""`` when its title shows that. A title given
        whole can match with no word scored, such as an emoji."""
        if self.best_field and self.best_field_score >= self.content:
            if self.best_field == "title":
                return ""
            noun = "word" if len(self.best_words) == 1 else "words"
            return f"{_REASON_FIELDS[self.best_field]} the {noun} {_and_list(self.best_words)}."
        if self.content_kind == "meaning":
            return "The chat is close in meaning."
        return CHAT_REASON if self.content else ""


def _field_scores(entries: list[Entry], words: list[Word], ask: str) -> dict[str, _Score]:
    scores: dict[str, _Score] = {}
    seen: Seen = {}
    for entry in entries:
        score = _Score(entry, whole=is_whole(ask, entry.title))
        for name, text in (
            ("title", entry.title),
            ("summary", entry.goals or entry.summary),
            ("folder", entry.folder),
        ):
            match = match_text(words, text, seen)
            if match.value:
                score.note_field(name, match.value * _FIELD_WEIGHTS[name], match.shown)
        tags = [match_text(words, tag, seen) for tag in entry.tags]
        best = max(tags, key=lambda tag: tag.value, default=None)
        if best is not None and best.value:
            score.note_field("tag", best.value * _FIELD_WEIGHTS["tag"], best.shown)
        scores[entry.slot] = score
    return scores


#: The one folder of :func:`_roster_scope`: no folder id holds a NUL.
_ROSTER_FOLDER: Final = "\0roster"


def _roster_scope(entries: list[Entry]) -> "FolderScope":
    """The search scope that holds the transcript files of *entries*.

    A folder scope is applied before the search counts its scan window
    (``session.search_scan_window``) and before the meaning leg ranks, so neither is
    spent on a transcript the roster leaves out."""
    from kiro_crew.search_folder_scope import FolderScope

    return FolderScope.with_open_tabs(
        {_ROSTER_FOLDER}, entries, lambda entry: (entry.file,), lambda _entry: _ROSTER_FOLDER
    )


def _content_hits(
    log: "ConversationLog", query: str, scope: "FolderScope", limit: int
) -> "SearchRows":
    """BLOCKING. The content search rows of *scope* for *query*, judged as the search
    route judges, and each file as the roster judges it (``open_files``), in the lock hold
    that reads its snippet. A scope also admits a file whose name only folds to one of it:
    that is another chat, so it is left out. Each snippet is cut from its whole message,
    redacted, and put on one line; the caller then redacts that line, as the route does."""
    from kiro_crew.dashboard.handlers.sessions import (
        _search_excluding_incognito,
    )

    shared = shared_stores()

    def _may_read(file: str) -> bool:
        return file in scope.live_folder_of and file in open_files(log, [file], shared)[0]

    return _search_excluding_incognito(log, query, limit, folders=scope, may_read=_may_read)


@dataclass
class _Coverage:
    """How much of the roster's chats the content search read."""

    #: The search could not run, or failed.
    unavailable: bool = False
    #: The ask has no word that a chat can be searched for.
    no_words: bool = False
    #: The search is still reading chats for the first time (:data:`CONTENT_WAIT_S`).
    late: bool = False
    #: Chats past the search's scan window.
    past_window: int = 0
    #: Keys of the matching chats whose file another writer held.
    held: set[str] = field(default_factory=set)
    #: The meaning index is still being built, so a chat close in meaning may be missing.
    meaning_unread: bool = False
    #: A search filled its rows, so more sessions than those may match.
    full: bool = False

    @property
    def unread(self) -> int:
        return self.past_window + len(self.held)


def _content_search(
    log: "ConversationLog", entries: list[Entry], words: list[Word], scores: dict[str, _Score]
) -> _Coverage:
    """BLOCKING. Add the content search's hits to *scores*; raises when it fails.

    The whole ask first (every word that matters must be in a chat or its title, as in
    the search box), by stems so ``fixing`` finds ``fix``. When that finds fewer than
    :data:`FIND_MAX_MATCHES` sessions, its longest words are searched one at a time.
    """
    from kiro_crew.history_search import semantic_incomplete
    from kiro_crew.search_shown_text import installed_text

    scope = _roster_scope(entries)
    # Several tabs can show one transcript: each has its matches.
    tabs: dict[str, list[str]] = {}
    for entry in entries:
        tabs.setdefault(entry.file, []).append(entry.slot)
    coverage = _Coverage()
    every, alone = searches(words)
    if every is None:
        return _Coverage(no_words=bool(words))

    #: The sessions that each word was found in: a part of it adds nothing more there.
    having: dict[str, set[str]] = {}

    def _note(score: _Score, row: dict[str, Any], weight: float, share: float) -> None:
        kind, text = str(row.get("match") or ""), installed_text(str(row.get("snippet") or ""))
        if kind == "meaning":
            value = _MEANING_WEIGHT * share
        else:
            # Judged by the excerpt, which the search read under the transcript lock.
            shown = match_text(words, f"{score.entry.title} {text}")
            value = weight * share
            value *= _CLOSE_SHARE + (1 - _CLOSE_SHARE) * shown.value / len(words)
        score.note_content(value, kind, cut(text, SUMMARY_MAX_CHARS))

    def _add(search: Search, weight: float) -> set[str]:
        hits = _content_hits(log, search.query, scope, CONTENT_ROWS)
        coverage.past_window = max(coverage.past_window, hits.eligible - hits.searched)
        coverage.held.update(hits.held)
        coverage.meaning_unread = coverage.meaning_unread or semantic_incomplete(hits)
        coverage.full = coverage.full or len(hits) >= CONTENT_ROWS
        found: set[str] = set()
        had = having.get(search.word, set())
        for rank, row in enumerate(hits):
            for slot in tabs.get(str(row.get("key") or ""), ()):
                if slot not in found and slot not in had:
                    _note(scores[slot], row, weight, 1 - rank / CONTENT_ROWS)
                found.add(slot)
        having[search.word] = had | found
        return found

    found = _add(every, _CONTENT_WEIGHT)
    if len(found) >= FIND_MAX_MATCHES or (len(alone) < 2 and len(words) < 2):
        return coverage
    asked = list(dict.fromkeys(search.word for search in alone))[:_WORD_SEARCHES]
    for search in alone:
        usual = search.word in asked and search.telling
        if not usual and any(score.total > 0 for score in scores.values()):
            continue
        _add(search, _WORD_WEIGHT)
    return coverage


def _with_content(
    log: "ConversationLog", entries: list[Entry], words: list[Word], fields: dict[str, _Score]
) -> tuple[dict[str, _Score], _Coverage]:
    """BLOCKING (transcript reads). A copy of *fields* with the content search's hits
    added, and how much of the chats that search read. *fields* itself is not changed: an
    answer that does not wait for this uses it."""
    scores = {slot: replace(score) for slot, score in fields.items()}
    try:
        return scores, _content_search(log, entries, words, scores)
    except Exception as exc:
        logger.warning("desktop agent find: content search failed: %s", type(exc).__name__)
        return fields, _Coverage(unavailable=True)


#: The newest content search. One runs at a time: the first reads every chat of the roster,
#: and the next find then has them. Its result holds every session's texts, so it is let go
#: once it ends, whether or not its find still waits.
_running: "asyncio.Future[Any] | None" = None  # process-cache-ok: _let_go clears it


def _let_go(search: "asyncio.Future[Any]") -> None:
    global _running
    if _running is search:
        _running = None


async def _scored(
    log: "ConversationLog | None",
    entries: list[Entry],
    words: list[Word],
    ask: str,
    end: float,
) -> tuple[dict[str, _Score], _Coverage]:
    """Every session's score, with the chats' text when it is read by *end* (loop time)."""
    global _running
    fields = await asyncio.to_thread(_field_scores, entries, words, ask)
    if log is None:
        return fields, _Coverage(unavailable=True)
    if not entries:
        return fields, _Coverage()
    loop = asyncio.get_running_loop()
    while _running is not None and not _running.done() and _running.get_loop() is loop:
        await asyncio.wait({_running}, timeout=max(0.0, end - loop.time()))
        if loop.time() >= end:
            return fields, _Coverage(late=True)
    # Recorded before the first await, so an overlapping find waits for it.
    search = _running = asyncio.ensure_future(
        asyncio.to_thread(_with_content, log, entries, words, fields)
    )
    search.add_done_callback(_let_go)
    await asyncio.wait({search}, timeout=max(0.0, end - loop.time()))
    return search.result() if search.done() else (fields, _Coverage(late=True))


def _unread_words(summaries: int, coverage: _Coverage, *, missed: int | None = None) -> str:
    """What was not read, in a sentence, or ``""`` when everything was. *missed*, given for
    a miss, is how many sessions could not be read at all; a miss also names the chats that
    an ask of one character leaves out."""
    parts = []
    if missed:
        parts.append("1 session" if missed == 1 else f"{missed} sessions")
    if summaries:
        parts.append("1 summary" if summaries == 1 else f"{summaries} summaries")
    if coverage.unavailable or coverage.late or (coverage.no_words and missed is not None):
        parts.append("the chats' text")
    elif chats := coverage.unread:
        parts.append(f"the text of {chats} chat{'' if chats == 1 else 's'}")
    if coverage.meaning_unread:
        parts.append("the meaning of some chats")
    return f"Not read: {_and_list(tuple(parts))}." if parts else ""


async def _all(entries: list[Entry]) -> Roster:
    return Roster(entries)


async def find(
    log: "ConversationLog | None",
    entries: list[Entry],
    query: str,
    *,
    within: float | None = None,
    still: Callable[[list[Entry]], Awaitable[Roster]] = _all,
    unreadable: int = 0,
) -> dict[str, Any]:
    """The ``sessions_find`` answer for *query* over *entries*. *within* is what is left of
    :data:`CONTENT_WAIT_S` when the summaries were read first. *still* keeps the entries that
    may be answered once everything is read (``desktop_agent_sessions.still_roster``).
    *unreadable* is how many sessions the roster left out as such (``Roster.unreadable``); a
    miss counts the larger of that and what *still* leaves out so."""
    end = asyncio.get_running_loop().time()
    end += CONTENT_WAIT_S if within is None else max(0.0, within)
    # Off the loop: the first Chinese ask loads the dictionary.
    asked = await asyncio.to_thread(ask_words, query)
    # The words that matter first, so a lone character never takes one's place.
    asked.sort(key=lambda word: word.light)
    words, left_out = asked[:QUERY_MAX_TOKENS], asked[QUERY_MAX_TOKENS:]
    # A title can hold no word at all, such as an emoji: given whole, it is the one.
    if not words and not any(is_whole(query, entry.title) for entry in entries):
        say = "Say a few words the session was about."
        return {"say": say, "matches": [], "hint": OLDER_CHATS_HINT}
    scores, coverage = await _scored(log, entries, words, query, end)
    kept = await still(entries)
    entries, unreadable = kept.entries, max(unreadable, kept.unreadable)
    scores = {entry.slot: scores[entry.slot] for entry in entries}
    ranked = sorted(
        (s for s in scores.values() if s.whole or s.total > 0),
        key=lambda s: (not s.whole, -s.total, *newest_first(s.entry.last_activity)),
    )
    top = ranked[:FIND_MAX_MATCHES]
    matches = []
    for score in top:
        row = score.entry.as_row()
        if reason := score.reason():
            row["reason"] = reason
        if score.snippet and score.content >= score.best_field_score:
            row["snippet"] = score.snippet
        matches.append(row)
    more = len(ranked) - len(top)
    exact = bool(top) and top[0].whole
    # Quoted, so a title with its own words or stops reads as one name.
    title = matches[0]["title"] if matches else ""
    best = f'"{title}"' if title else NO_TITLE_WORDS
    summaries = sum(entry.summary_unread for entry in entries)
    unread = _unread_words(summaries, coverage, missed=None if matches else unreadable)
    if not matches:
        said = cut(clean_text(query), _SAID_QUERY_CHARS)
        say = f'No open session matches "{said}"{" in what was read" if unread else ""}.'
    elif not exact:
        say = f"Nothing matches exactly. Nearest: {best}."
        if more and coverage.full:
            say += f" At least {len(ranked)} are near it."
    elif len(matches) == 1:
        say = f"Found {best}."
    elif more:
        total = f"At least {len(ranked)}" if coverage.full else str(len(ranked))
        say = f"{total} matches, the best {len(matches)} here. Best: {best}."
    else:
        say = f"{len(matches)} matches. Best: {best}."
    # A word of its title finds a session some of which was read, not one read nowhere.
    partly = _unread_words(summaries, coverage, missed=None if matches else 0)
    ask = LATE_HINT if coverage.late else UNREAD_HINT if partly else ""
    hints = [" ".join(filter(None, (unread, ask)))]
    if left_out:
        named = clean_text(_and_list(tuple(word.text for word in left_out)))
        hints.append(f"Only {QUERY_MAX_TOKENS} words of the query were matched. Left out: {named}.")
    if coverage.no_words:
        hints.append("The chats were not searched: one character is too short for that.")
    if not exact:
        hints.append(OLDER_CHATS_HINT)
    answer: dict[str, Any] = {
        "say": " ".join(filter(None, (say, unread))),
        "matches": matches,
        "more": more,
    }
    if hint := " ".join(filter(None, hints)):
        answer["hint"] = hint
    return answer


__all__ = ["CONTENT_WAIT_S", "FIND_MAX_MATCHES", "find"]
