"""The short strings the security event log's redaction pass has already found clean.

Every SEL row runs the full credential pass over each of its free-form strings, on the
caller's thread and again in the writer (``sel._redact_text``). A governed decision
writes several ``governance_decision`` rows whose strings repeat from row to row: the
audit tool name, the scope, the outcome, the metadata keys, the rule, the reason, the
list item. Each is a few dozen characters and each costs a full plan.

This module remembers the strings a full pass left UNCHANGED, so the next pass over the
same string returns it without scanning again. It only ever answers "this exact string
came back unchanged": a string the pass rewrote (a credential, a fail-closed
placeholder) is never stored, so a hit can only return the input itself, and a secret
the pass found is never held here. Nothing about the output changes: a hit returns what
the full pass returned for the same input under the same conditions.

The pass is a pure function of the text only while nothing else feeds it, so a string
is looked up or stored only when all of these hold; otherwise the caller runs the full
pass, as if this module did not exist:

* it is at most :data:`MAX_CHARS` characters and every character is in
  :data:`_SAFE_RE`'s set, which has no ``=``, ``?``, ``&``, ``#`` or ``%``: no query
  parameter, so the owner's companion ``?token=`` exemption (installed-context state)
  cannot be what kept the string unchanged, and no control, non-ASCII or ignorable
  character, so no reading the plan takes depends on more than the characters;
* no stream look-behind window and no raw-offset map is set in the calling context
  (the two context variables the credential plan reads besides the text);
* the detector table loaded and has not failed: a broken table makes every pass fail
  closed, and that must keep happening.

Bounded: at most :data:`MAX_ENTRIES` strings; the set is emptied when full rather than
evicted piecemeal, which keeps the hot path to one membership test. Thread-safe under the
GIL: a lookup and an insert are single set operations, and a reader racing a clear only
runs the full pass. :func:`reset` empties it, for a test that patches the redactor.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable

#: The longest string remembered. Audit identifiers (an item, a scope, a reason) fit.
MAX_CHARS = 128
#: The most strings remembered before the set is emptied.
MAX_ENTRIES = 1024

#: Printable ASCII without ``=``, ``?``, ``&``, ``#``, ``%`` or a backslash.
_SAFE_RE = re.compile(r"[A-Za-z0-9 _.,:;/()\[\]<>'\"+*@!|~^$`{}-]*")

_clean: set[str] = set()


def _eligible(text: str) -> bool:
    """Whether a pass over *text* depends on nothing but *text* right now."""
    if len(text) > MAX_CHARS or _SAFE_RE.fullmatch(text) is None:
        return False
    # Only modules the redaction pass already loaded: importing one here (the
    # redaction package imports kiro_crew.sel, which imports this module) could
    # raise where the full pass would fail closed and still write its row.
    compat = sys.modules.get("kiro_crew.security.redaction_structured.compat")
    headers = sys.modules.get("kiro_crew.security.redaction_structured.headers")
    if compat is None or headers is None:
        return False
    try:
        if compat._LOAD_FAILED:
            return False
        return compat._LOOK_BEHIND.get() is None and headers.RAW_OFFSETS.get() is None
    except Exception:
        return False


def redact(text: str, full_pass: Callable[[str], str]) -> str:
    """``full_pass(text)``, without re-running it for a string it already left unchanged."""
    if text in _clean and _eligible(text):
        return text
    # Eligibility is judged after the pass as well: the first pass in a process is
    # what loads the detector modules the check reads.
    out = full_pass(text)
    if out == text and _eligible(text):
        if len(_clean) >= MAX_ENTRIES:
            _clean.clear()
        _clean.add(text)
    return out


def reset() -> None:
    """Forget every remembered string."""
    _clean.clear()


def size() -> int:
    """How many strings are remembered."""
    return len(_clean)
