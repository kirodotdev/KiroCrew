"""SQLite import shim + FTS5 capability probe, and the rollback a failed write runs.

KiroCrew's memory and knowledge stores require SQLite's FTS5 full-text
extension. We prefer ``pysqlite3`` (which bundles a recent SQLite with FTS5)
when present, and fall back to the stdlib ``sqlite3``.

``pysqlite3-binary`` only ships wheels for Linux x86_64 (see setup.cfg), so on
macOS and Linux aarch64 we rely on the host's stdlib SQLite having FTS5 built
in. Modern macOS and mainstream Linux distros do, but minimal container images
occasionally compile SQLite without ``SQLITE_ENABLE_FTS5``. When that happens,
``CREATE VIRTUAL TABLE ... USING fts5`` raises ``no such module: fts5`` — and a
naive delete-and-retry self-heal loops on the same failure forever. This module
provides a one-shot probe so callers can fail loudly with an actionable message
instead.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from functools import lru_cache
from types import ModuleType
from typing import TYPE_CHECKING, Any

# The CJK script helpers live in ``cjk_script`` (no SQLite driver); served here
# for the callers and tests that read them from this module.
from kiro_crew.cjk_script import (  # noqa: F401 - re-exported
    _CJK_MIN,
    _CJK_PATTERN,
    _CJK_RANGES,
    _KANA_RANGES,
    is_cjk_char,
    is_kana_char,
    script_runs,
)

try:
    import pysqlite3
except ImportError:  # pragma: no cover - a wheel exists for some platforms only
    pysqlite3 = None  # type: ignore[assignment]


def _fts5_words(query: str) -> list[str]:
    """Split ``query`` into words SQLite can take in a MATCH expression.

    A NUL ends the expression inside its quoted word, and a lone surrogate (a
    JSON escape, a query cut mid-emoji) cannot be bound: either fails the whole
    query. The NUL is taken out, which joins the word around it, and the
    surrogate becomes ``?``, which FTS5 reads as a gap between words.
    """
    return query.replace("\0", "").encode("utf-8", "replace").decode("utf-8").split()


def fts5_quote_tokens(query: str) -> list[str]:
    """Quote each whitespace-separated token of ``query`` for FTS5 MATCH.

    One escaping dialect for every FTS5 reader in the tree. A token becomes a
    quoted string, so FTS5 reads it as text rather than syntax: unquoted, ``-``
    ``.`` and a bare ``AND`` are operators, which makes the everyday queries
    (``PROJ-123``, ``hooks.py``) raise inside the driver. Internal double quotes
    are doubled, the escape FTS5 defines for its own string literals.

    Returns the tokens rather than a finished expression: how they are joined is
    a per-surface product decision, not an escaping one. Memory search ANDs them
    (the user typed every word deliberately); knowledge retrieval drops stopwords
    and ORs them (natural-language recall).
    """
    return ['"' + token.replace('"', '""') + '"' for token in _fts5_words(query)]


def fts5_segment_for_index(text: str) -> str:
    """Insert token boundaries around every CJK character.

    FTS5's default ``unicode61`` tokenizer classifies CJK ideographs as letters,
    so it stores a whole spaceless run as ONE token -- an entire clause becomes a
    single term and no query can address a word inside it. Padding each CJK
    character with spaces makes the tokenizer emit one term per character, which
    lets a query address an adjacent character pair as an FTS5 *phrase* (see
    :func:`fts5_cjk_match_groups`).

    Only the copy handed to the FTS index is transformed. On an external-content
    table (``content=items``) the stored column values are never read from the
    index, so ``snippet()`` and ``highlight()`` still see the original text.

    Non-CJK text is returned byte-identical, so Latin, Cyrillic and numeric
    matching keep their present behaviour exactly.

    Every writer of a segmented index MUST route through this function --
    including the ``'delete'`` command, which is matched against the terms that
    were originally indexed. Deleting with un-segmented text leaves the old
    terms in place, and FTS5's ``'integrity-check'`` does NOT report it.

    Substitution is a single C-level pass, so a document with no CJK -- the
    common case, and possibly megabytes of it on this write path -- costs one
    scan and returns the original object rather than rebuilding it.
    """
    if not text:
        return text
    return _CJK_PATTERN.sub(r" \1 ", text)


def _cjk_run_alternatives(run: str) -> list[str]:
    """Quoted FTS5 phrases matching ``run`` inside a character-segmented index.

    A run of n characters yields its n-1 overlapping bigrams, each as a phrase
    over the segmented characters -- two characters separated by a space, quoted
    as one FTS5 phrase. Bigrams are alternatives rather than requirements: it is
    the same adjacency floor the session search applies -- a hit needs at least
    one adjacent character pair, which keeps a document that merely scatters the
    same characters out of the result set, while still matching a document that
    spells the words apart. A single-character run has no bigram and contributes
    the character itself.
    """
    if len(run) == 1:
        return ['"' + run + '"']
    return ['"' + run[i] + " " + run[i + 1] + '"' for i in range(len(run) - 1)]


def fts5_cjk_match_groups(query: str) -> list[str]:
    """Build one FTS5 sub-expression per whitespace token of ``query``.

    Returns finished, parenthesised sub-expressions; how they are joined stays a
    per-surface recall decision, exactly as with :func:`fts5_quote_tokens`.
    Memory-style surfaces AND the groups (every word was typed deliberately),
    knowledge retrieval ORs them (natural-language recall).

    Within one token, script runs are ANDed -- a token that mixes Latin and CJK
    must match both halves -- and the bigrams of a CJK run are ORed, per
    :func:`_cjk_run_alternatives`.

    A query with no CJK produces exactly the quoted tokens
    :func:`fts5_quote_tokens` would produce, so callers keep their present
    behaviour on non-CJK input.
    """
    groups: list[str] = []
    for token in _fts5_words(query):
        parts: list[str] = []
        for chunk, cjk in script_runs(token):
            if not cjk:
                parts.append('"' + chunk.replace('"', '""') + '"')
                continue
            alts = _cjk_run_alternatives(chunk)
            parts.append(alts[0] if len(alts) == 1 else "(" + " OR ".join(alts) + ")")
        if not parts:
            continue
        groups.append(parts[0] if len(parts) == 1 else "(" + " AND ".join(parts) + ")")
    return groups


def resolve_sqlite3() -> ModuleType:
    """Return the driver module the tree binds as ``sqlite3``.

    ``pysqlite3`` when it is really installed, the standard library otherwise.
    A successful ``import pysqlite3`` does not prove the driver is there: a
    bundle prune that strips the native extension can leave the package
    directory behind empty, and Python imports an empty directory as a PEP 420
    namespace package. Nothing raises, the module has no ``connect``, and the
    first query dies with ``AttributeError: module 'pysqlite3' has no attribute
    'connect'`` -- uncaught, at startup. Probing ``connect`` sends that husk
    down the stdlib path a plain ``except ImportError`` was always meant to
    take.
    """
    if pysqlite3 is None or not hasattr(pysqlite3, "connect"):
        # Imported only here: a process whose driver is ``pysqlite3`` never loads
        # the standard library's driver too.
        import sqlite3 as _stdlib_sqlite3

        return _stdlib_sqlite3
    return pysqlite3


# Resolved once per process and re-exported, so every importer binds THIS module
# object and the probe cannot hold at one import site but not the next. The type
# checker reads the stdlib module: the two drivers share the DB-API surface this
# tree uses, and ``pysqlite3`` ships no stubs.
if TYPE_CHECKING:
    import sqlite3
else:
    sqlite3 = resolve_sqlite3()

__all__ = [
    "sqlite3",
    "resolve_sqlite3",
    "fts5_available",
    "FTS5_UNAVAILABLE_HINT",
    "PYSQLITE3_REQUIREMENT",
    "require_fts5",
    "fts5_quote_tokens",
    "fts5_segment_for_index",
    "fts5_cjk_match_groups",
    "is_cjk_char",
    "is_kana_char",
    "script_runs",
    "rollback_if_open",
]

#: ``setup.cfg``'s ``pysqlite3-binary`` spec without its marker. Install hints print it, since
#: a bare name can resolve to a wheel ``setup.cfg`` excludes; ``test_sqlite_compat`` pins it.
PYSQLITE3_REQUIREMENT = "pysqlite3-binary>=0.5.4,!=0.5.4.post2"

# POSIX quoting: both hint lines are Linux, where an unquoted ``>`` is a redirect.
_PIP_INSTALL_PYSQLITE3 = f"pip install {shlex.quote(PYSQLITE3_REQUIREMENT)}"

FTS5_UNAVAILABLE_HINT = (
    "SQLite FTS5 full-text extension is not available in this Python's sqlite3 "
    "build. KiroCrew memory and knowledge search require it.\n"
    f"  - Linux x86_64 before Python 3.14: {_PIP_INSTALL_PYSQLITE3} "
    "(Kiro Crew depends on it there).\n"
    "  - Other Linux (aarch64, Python 3.14) / minimal images: install a python3 "
    f"whose libsqlite3 was built with SQLITE_ENABLE_FTS5, or `{_PIP_INSTALL_PYSQLITE3}` "
    "if a wheel exists for your platform.\n"
    "  - macOS: the system Python and Homebrew Python both ship FTS5; reinstall "
    "Python from python.org or Homebrew if this fails."
)


@lru_cache(maxsize=1)
def fts5_available() -> bool:
    """Return True if the resolved sqlite3 module supports FTS5.

    Probes an in-memory database once and caches the result for the process.
    """
    try:
        conn = sqlite3.connect(":memory:")
    except Exception:  # pragma: no cover - sqlite itself broken
        return False
    try:
        conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def require_fts5() -> None:
    """Raise RuntimeError with an actionable hint if FTS5 is unavailable."""
    if not fts5_available():
        raise RuntimeError(FTS5_UNAVAILABLE_HINT)


def rollback_if_open(conn: sqlite3.Connection) -> None:
    """Roll back *conn*'s transaction unless SQLite has already ended it.

    For a writer's ``except`` block, before it re-raises. On some errors (a full
    disk, an I/O error) SQLite rolls the whole transaction back itself before the
    error reaches Python ("Response To Errors Within A Transaction",
    https://www.sqlite.org/lang_transaction.html). A ``ROLLBACK`` after that fails
    with "cannot rollback - no transaction is active", which would replace the
    error that names the cause. Other errors leave the transaction open, so this
    checks rather than assumes; a ``ROLLBACK`` that then fails still raises.
    """
    if conn.in_transaction:
        conn.execute("ROLLBACK")


def rows_in_one_step(
    conn: sqlite3.Connection, columns: str, source: str, params: Sequence[object] = ()
) -> list[list[Any]]:
    """Every row of ``SELECT <columns> FROM <source>``, handed over as one value.

    The driver gives the interpreter lock away for every row it steps to. While another
    thread computes, each row then waits one switch interval to get the lock back: 2,000
    small rows take seconds, against a few milliseconds as one value. For a read that
    returns hundreds of rows while a person waits.

    *columns* and *source* are the caller's own SQL; values go through *params*. A column
    is an integer, text or NULL. JSON has no bytes, so read a BLOB through ``hex()``.
    """
    packed = conn.execute(
        f"SELECT json_group_array(json_array({columns})) FROM {source}", tuple(params)
    ).fetchone()
    return json.loads(packed[0])
