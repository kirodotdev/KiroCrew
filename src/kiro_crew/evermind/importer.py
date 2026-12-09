"""Importing an exported chat into Evermind's memory.

The file is the one ``GET /api/chat/slots/{slot}/export`` writes (a
``.kcsession.json.gz`` session bundle). The gateway route reads and checks it
with the session import's own reader (``session_transfer``) and redacts its rows
the same way; this module turns the checked rows into tree records and appends
them. Nothing here reads a request or a path.

What lands, in the file's order:

* one ``event`` line this module writes (never one from the file), naming the
  chat's title, how many messages follow and the dates they span, so a later
  turn can tell what was said in that chat from what was said here;
* each ``user`` row as a ``user`` message and each ``assistant`` row as an
  ``agent`` message, with the row's own time. A row whose text is empty after
  redaction is skipped and counted.

A file already imported (the same rows, by digest) is refused, so a second
import never doubles the memory silently.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kiro_crew.evermind.constants import KIND_AGENT, KIND_EVENT, KIND_USER

#: Caps on one import. Over any of them the file is refused, never cut.
#: shortcut: fixed caps sized for a long chat; make them settings if a real
#: export runs past them.
MAX_PACKED_BYTES = 16 * 1024 * 1024
MAX_MESSAGES = 5_000
MAX_MESSAGE_CHARS = 200_000
MAX_TOTAL_CHARS = 8_000_000

#: The longest title the marker line quotes.
_TITLE_CHARS = 120

_KIND_FOR_ROLE = {"user": KIND_USER, "assistant": KIND_AGENT}


@dataclass
class ImportPlan:
    """What an import adds: the records in order, and what it left out."""

    title: str
    digest: str
    records: list[tuple[str, str, str]] = field(default_factory=list)
    skipped_empty: int = 0
    first: str = ""
    last: str = ""

    @property
    def messages(self) -> int:
        """The chat's messages that land (the marker line not counted)."""
        return len(self.records) - 1 if self.records else 0

    def summary(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "messages": self.messages,
            "adds": len(self.records),
            "skipped_empty": self.skipped_empty,
            "first": self.first,
            "last": self.last,
        }


class ImportRefused(ValueError):
    """The file cannot be imported; ``code`` names why for the client."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def check_size(messages: list[dict[str, Any]]) -> None:
    """Refuse a chat over the caps (checked on the read rows, before redaction)."""
    if len(messages) > MAX_MESSAGES:
        raise ImportRefused(
            f"the file holds {len(messages)} messages; at most {MAX_MESSAGES} import at once",
            "evermind_import_too_many",
        )
    total = 0
    for i, m in enumerate(messages):
        size = len(m.get("content") or "")
        if size > MAX_MESSAGE_CHARS:
            raise ImportRefused(
                f"message {i} is {size} characters; at most {MAX_MESSAGE_CHARS} import",
                "evermind_import_message_too_long",
            )
        total += size
    if total > MAX_TOTAL_CHARS:
        raise ImportRefused(
            f"the file holds {total} characters; at most {MAX_TOTAL_CHARS} import at once",
            "evermind_import_too_large",
        )


def digest(rows: list[dict[str, Any]]) -> str:
    """One chat's identity: its rows' roles, texts and times, in order."""
    body = json.dumps(
        [[r.get("role"), r.get("content"), r.get("ts")] for r in rows], ensure_ascii=False
    )
    return hashlib.sha256(body.encode("utf-8", "surrogatepass")).hexdigest()


def _iso(ts: Any) -> str:
    """*ts* as the tree stores dates, or "" when it is not an ISO time."""
    if not isinstance(ts, str) or not ts:
        return ""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).isoformat(timespec="seconds")
    except ValueError:
        return ""


def _when(date: str) -> str:
    return date[:16].replace("T", " ")


def _flat_title(title: str) -> str:
    text = " ".join(title.split()).replace('"', "'")
    return text[:_TITLE_CHARS] or "Untitled"


def plan(title: str, rows: list[dict[str, Any]], raw_digest: str) -> ImportPlan:
    """The records an import of *rows* adds. *rows* are the read, redacted rows,
    each ``{role, content, ts}`` with ``role`` ``user`` or ``assistant``."""
    out = ImportPlan(title=_flat_title(title), digest=raw_digest)
    body: list[tuple[str, str, str]] = []
    for row in rows:
        kind = _KIND_FOR_ROLE.get(str(row.get("role")))
        text = str(row.get("content") or "")
        if kind is None or not text.strip():
            out.skipped_empty += 1
            continue
        body.append((kind, text, _iso(row.get("ts"))))
    if not body:
        return out
    dates = [d for _, _, d in body if d]
    out.first, out.last = (dates[0], dates[-1]) if dates else ("", "")
    span = f"{_when(out.first)} to {_when(out.last)} UTC" if dates else "dates unknown"
    marker = (
        f'Imported from another chat, "{out.title}": the next {len(body)} messages '
        f"({span}) were said there, not in this chat."
    )
    out.records = [(KIND_EVENT, marker, out.first), *body]
    return out


def apply(tree: Any, p: ImportPlan, now: str) -> int:
    """Append *p* to *tree* (on the tree's worker). Returns the first new index.

    Refuses a chat already imported. Never call with an empty plan."""
    done = tree.store.load_imports()
    if any(r.get("digest") == p.digest for r in done):
        raise ImportRefused(
            "this chat is already in Evermind's memory", "evermind_import_duplicate"
        )
    first = tree.count
    for kind, text, date in p.records:
        tree.append(kind, text, date or None)
    done.append({"digest": p.digest, "title": p.title, "messages": p.messages, "at": now})
    tree.store.save_imports(done)
    return first


def already_imported(tree: Any, raw_digest: str) -> bool:
    return any(r.get("digest") == raw_digest for r in tree.store.load_imports())
