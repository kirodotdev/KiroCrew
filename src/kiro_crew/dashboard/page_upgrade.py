"""The upgrade hint: on a Heartbeat, a Bot whose page has hand-written fields that go
stale, and that a fold or a refresh script could feed, is told so once per page version.

:func:`note_for` asks the Bot to ASK its owner in its chat whether to make one new page
version; nothing here changes a page, and the Bot changes nothing before the owner's yes,
so it needs no switch. :func:`mark_noted` records each noted version in a small book,
read strictly and written under ``book_lock`` (``kirocrew agent delete``'s
:func:`forget` writes it from another process).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The page versions already noted, ``{slug: instance_version}``.
#: Starts with ``_``, which no crew slug does, so no Bot's panel record can name it.
BOOK_NAME: Final[str] = "_dashboard-upgrade-notes.json"
_BOOK_LOCK = threading.Lock()
#: The book paths already logged as unreadable, so a broken book is said once.
_UNREADABLE_LOGGED: set[str] = set()
#: ``(slug, version)`` told in this process whose book write failed, so a book that
#: reads but cannot be written does not repeat the question on every Heartbeat.
_TOLD: set[tuple[str, int]] = set()
#: At most this many fields are named; the rest are counted.
MAX_NAMED: Final[int] = 6

#: A word in a field name -> the fold that already records it.
#: shortcut: a name heuristic; it can miss a field or name one that is a real verdict,
#: which is why it only suggests. Upgrade to a source hint in the model if a page needs
#: to silence it.
_FOLD_WORDS: Final[dict[str, str]] = {
    **dict.fromkeys(("worker", "workers"), "workers"),
    **dict.fromkeys(("work", "items", "tasks", "pr", "prs"), "work"),
    **dict.fromkeys(("goals", "milestones"), "goal"),
    **{w: w for w in ("workstreams", "waiting", "approvals")},
}
#: A word in a field name that names outside data no fold records: a refresh script
#: can feed it. shortcut: the same name heuristic.
_OUTSIDE_WORDS: Final[frozenset[str]] = frozenset(
    "ci build builds checks pipeline pipelines deploy deploys deployments tickets issues "
    "incidents alarms".split()
)
_WORDS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def _book_path() -> Any:
    from kiro_crew.agent_panel import panel_dir

    return panel_dir() / BOOK_NAME


def _read_book_strict() -> dict[str, Any]:
    """A missing book reads as empty; any other failure raises, so an unreadable book
    neither repeats the hint nor is written over."""
    try:
        text = _book_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{BOOK_NAME} does not hold an object")
    return raw


def _change(slug: str, version: int | None) -> bool:
    """Set Bot *slug*'s noted *version*, or drop its row for ``None``, under the book's
    thread and file lock. Blocking IO; never raises."""
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.dashboard.book_lock import book_locked

    try:
        with book_locked(_book_path(), _BOOK_LOCK):
            book = _read_book_strict()
            if version is None and book.pop(slug, None) is None:
                return True
            if version is not None:
                book[slug] = int(version)
            atomic_write(_book_path(), json.dumps(book, sort_keys=True) + "\n")
        return True
    except Exception:
        logger.warning("page upgrade: the book row of %r was not written", slug, exc_info=True)
        return False


def stale_prone_fields(manifest: Any) -> list[str]:
    """Each agentic field of *manifest* that goes stale and whose name says a fold or a
    refresh script could feed it, as ``"<field> (bind the <fold> fold)"`` or
    ``"<field> (a refresh script)"``, sorted by name."""
    from kiro_crew.dashboard_agentic import stale_after_seconds

    out = []
    for name, spec in sorted(manifest.fields.items()):
        if not spec.agentic or stale_after_seconds(spec) <= 0:
            continue
        words = [w.lower() for w in _WORDS.findall(name)]
        fold = next((_FOLD_WORDS[w] for w in words if w in _FOLD_WORDS), "")
        if fold:
            out.append(f"{name} (bind the {fold} fold)")
        elif any(w in _OUTSIDE_WORDS for w in words):
            out.append(f"{name} (a refresh script)")
    return out


def _page_in_force(slug: str) -> tuple[int, Any]:
    """``(instance version, manifest)`` of the page on screen (the turn block's lookup,
    ``dashboard_agentic.page_in_force``); ``(0, None)`` for no page, a default page
    never adopted (no version a rollback could return to), or a page that changed
    during the read, which the next Heartbeat reads whole."""
    from kiro_crew.dashboard_agentic import page_in_force
    from kiro_crew.dashboard_templates import instance as instance_store

    found = page_in_force(slug)
    version = int(found[0].instance_version) if found is not None else 0
    if found is None or version < 1 or instance_store.read(slug).instance_version != version:
        return 0, None
    return version, found[1]


def note_for(slug: str) -> tuple[str, int]:
    """``(note, version)`` for Bot *slug*'s Heartbeat, or ``("", version)`` when none is
    due: an LTS build, no page, nothing to name, a version already noted, or a page or
    book that cannot be read. Blocking IO. TOTAL."""
    from kiro_crew.dashboard_agentic import stale_fields_enabled

    try:
        if not stale_fields_enabled():
            return "", 0
        version, manifest = _page_in_force(slug)
        rows = stale_prone_fields(manifest) if manifest is not None else []
    except Exception:
        logger.debug("page upgrade: %r's page is not readable", slug, exc_info=True)
        return "", 0
    if not rows:
        return "", version
    try:
        noted = _read_book_strict().get(slug)
    except Exception:
        # Named, not resolved again: the path itself may be what failed.
        if BOOK_NAME not in _UNREADABLE_LOGGED:
            _UNREADABLE_LOGGED.add(BOOK_NAME)
            logger.warning("page upgrade: %s is not readable; no hint is given", BOOK_NAME)
        return "", version
    if noted == version or (slug, version) in _TOLD:
        return "", version
    more = f", and {len(rows) - MAX_NAMED} more" if len(rows) > MAX_NAMED else ""
    note = (
        "[Dashboard upgrade] Your Dashboard page has fields you write by hand that go "
        f"stale between your turns, and something could keep them current: "
        f"{', '.join(rows[:MAX_NAMED])}{more}. Leave the page as it is for now. In this chat, "
        "ask your owner once whether you may make one new page version that feeds those "
        "fields that way, says that one dashboard_rollback undoes it, and changes "
        "nothing else; end the question with an [OPTIONS: ...] line. Only after they "
        "say yes, make it with dashboard_save and dashboard_apply. A field that is your "
        "own verdict stays as it is."
    )
    return note, version


def mark_noted(slug: str, version: int) -> None:
    """Record that Bot *slug* was told about page *version*; in memory too when the
    book cannot take it, so this process does not ask again."""
    if not _change(slug, version):
        _TOLD.add((slug, int(version)))


def forget(slug: str) -> None:
    """Drop Bot *slug*'s row when the Bot is deleted, so a Bot re-made under that slug
    gets its hint."""
    _change(slug, None)
