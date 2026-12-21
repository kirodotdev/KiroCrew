"""Read one stored lesson value, by the same rule on every path.

Kiro Crew writes a lesson row's ``value_json`` as JSON text, but a row edited by
hand or restored from a damaged copy can hold anything SQLite allows: text that is
not JSON, a BLOB, or JSON nested past the interpreter's recursion limit. Every path
that lists, counts, renders, scopes or deletes lessons skips such a row and keeps
the others. This decode is the one rule for which rows those are, so a row one path
skips cannot raise on another and fail a chat start or a dashboard page.
"""

from __future__ import annotations

import json

#: What :func:`decode_lesson_value` answers for a stored value that does not decode.
#: Not ``None``: a stored JSON ``null`` decodes to ``None``.
UNREADABLE: object = object()


def decode_lesson_value(value_json: object) -> object:
    """*value_json* decoded, or :data:`UNREADABLE` when it does not decode.

    Only text decodes. A BLOB is unreadable whatever its bytes: Kiro Crew writes
    text, so a BLOB is a row edited by hand, and the journal leaves that row out
    (``memory_record_metadata.binary_columns``), so the lesson reads do too.
    ``ValueError`` covers text that is not JSON and ``RecursionError`` a value nested
    past the interpreter's limit.
    """
    if not isinstance(value_json, str):
        return UNREADABLE
    try:
        return json.loads(value_json)
    except (ValueError, RecursionError):
        return UNREADABLE
