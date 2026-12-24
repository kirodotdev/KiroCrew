"""The upgrade note: tell a Bot once which fields on its live page go stale between turns.

Pages written before refresh scripts existed hold PR lists, CI states and the like in
hand-written (``dashboard_write``) fields, so they go stale between turns. On a Heartbeat
wake (``goal_reminder.fire``) :func:`note_for` reads the page in force and names each
such field (``dashboard_page_checks.stale_prone_fields``) with its fix: bind the fold
that records it, or add a refresh script. The Bot applies the fix itself as one new page
version, so one ``dashboard_rollback`` undoes it; nothing here rewrites a page.

Said once per page version: :func:`mark_noted` records the version a wake that carried
the note was dispatched with, in a small book in the data home (:data:`BOOK_NAME`). A new
version, the Bot's fix included, is read again, and a page with nothing to fix carries
no note.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The book of page versions already noted, ``{slug: instance_version}``.
BOOK_NAME: Final[str] = "dashboard-upgrade-notes.json"
#: Serializes the book's read-modify-write across this process's threads; the file
#: lock in :func:`_book_locked` does it across processes.
_BOOK_LOCK = threading.Lock()
#: The book paths already logged as unreadable, so a broken book is said once, not on
#: every Heartbeat.
_UNREADABLE_LOGGED: set[str] = set()
#: At most this many fields are named; the rest are counted.
MAX_NAMED: Final[int] = 6


def _book_path() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / BOOK_NAME


def _read_book_strict() -> dict[str, Any]:
    """The book for a rewrite: a missing file reads as empty, any other failure raises,
    so a transient read error never publishes an empty book over the real one. Every
    row comes back as written: a rewrite for one Bot never drops another's row, even
    one a person broke by hand (it reads as "not noted", so the hint is given)."""
    try:
        text = _book_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{BOOK_NAME} does not hold an object")
    return raw


def _read_book() -> dict[str, Any]:
    """The book for a test's look; the code reads it strictly (:func:`_read_book_strict`)."""
    return _read_book_strict()


def _book_locked() -> contextlib.AbstractContextManager[None]:
    """The book's read-modify-write, held against this process's threads and against
    another process (``kirocrew agent delete``'s :func:`forget`) with a file lock."""
    from kiro_crew.dashboard.book_lock import book_locked

    return book_locked(_book_path(), _BOOK_LOCK)


def _page_in_force(slug: str) -> tuple[int, dict[str, Any] | None]:
    """``(instance version, package)`` of the page in force; ``None`` for a template."""
    from kiro_crew.artifact_store.dashboard_package import parse_package
    from kiro_crew.dashboard_templates import instance as instance_store

    record = instance_store.read(slug)
    pinned = instance_store.pinned_package(record)
    if pinned is None:
        return record.instance_version, None
    try:
        return record.instance_version, parse_package(pinned.content)
    except Exception:
        return record.instance_version, None


def _fix_text(row: dict[str, str]) -> str:
    if row["fix"] == "fold" and row["path"]:
        return f'{row["field"]} (bind {{"fold": "{row["fold"]}", "path": "{row["path"]}"}})'
    if row["fix"] == "fold":
        # No path of that fold has the field's type: name the fold, never a wrong path.
        return f'{row["field"]} (bind a {row["fold"]} path of its type; see dashboard_types)'
    return f"{row['field']} (add a refresh script)"


def note_for(slug: str) -> tuple[str, int]:
    """``(note, version)`` for Bot *slug*'s wake, or ``("", version)`` when none is due.

    No note for a template page, a page with nothing to fix, or a version already
    noted. Blocking file IO. TOTAL: an unreadable page or book answers no note.
    """
    from kiro_crew.dashboard.handlers.dashboard_page_checks import stale_prone_fields

    try:
        version, package = _page_in_force(slug)
    except Exception:
        logger.debug("page upgrade: %r's page is not readable", slug, exc_info=True)
        return "", 0
    if package is None:
        return "", version
    try:
        noted = _read_book_strict().get(slug)
    except Exception:
        # Not "nothing noted": a hint given on every wake breaks once per version. The
        # file is left for a person to repair, and said once.
        path = str(_book_path())
        if path not in _UNREADABLE_LOGGED:
            _UNREADABLE_LOGGED.add(path)
            logger.warning("page upgrade: %s is not readable; no hint is given", path)
        return "", version
    if noted == version:
        return "", version
    rows = stale_prone_fields(package)
    if not rows:
        return "", version
    named = ", ".join(_fix_text(row) for row in rows[:MAX_NAMED])
    more = f", and {len(rows) - MAX_NAMED} more" if len(rows) > MAX_NAMED else ""
    note = (
        "[Dashboard upgrade] Your Dashboard page has fields you write by hand, so they go "
        f"stale between your turns: {named}{more}. Fix them as one new page version: "
        "dashboard_save with those fields bound to their folds or fed by a refresh entry, "
        "then dashboard_apply. Change nothing else on the page, so one dashboard_rollback "
        "undoes it. A field that is your own verdict can stay as it is."
    )
    return note, version


def mark_noted(slug: str, version: int) -> None:
    """Record that Bot *slug* was told about page *version*. Blocking IO; never raises."""
    from kiro_crew.atomic_write import atomic_write

    try:
        with _book_locked():
            book = _read_book_strict()
            book[slug] = int(version)
            atomic_write(_book_path(), json.dumps(book, sort_keys=True) + "\n")
    except Exception:
        logger.warning(
            "page upgrade: the noted version for %r was not recorded", slug, exc_info=True
        )


def forget(slug: str) -> None:
    """Drop Bot *slug*'s row from the book, when the Bot is deleted, so a Bot re-made
    under that slug gets its hint. Blocking IO; never raises."""
    from kiro_crew.atomic_write import atomic_write

    try:
        with _book_locked():
            book = _read_book_strict()
            if book.pop(slug, None) is not None:
                atomic_write(_book_path(), json.dumps(book, sort_keys=True) + "\n")
    except Exception:
        logger.warning("page upgrade: %r's noted version was not dropped", slug, exc_info=True)
