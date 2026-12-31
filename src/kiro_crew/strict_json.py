"""Keep workflow run records strict JSON: no ``Infinity``/``NaN`` tokens.

Python's ``json`` writes ``float('inf')`` and ``float('nan')`` as the bare
tokens ``Infinity`` and ``NaN`` and reads them back without complaint, but they
are not JSON: the dashboard's ``JSON.parse`` rejects the whole run snapshot. A
script reaches such a value easily -- ``ctx.budget.remaining()`` is ``math.inf``
when the run has no budget -- and so does a model reply parsed by ``json.loads``.

``json_portable`` is applied where script or agent values enter a run record
(event data, the run result, per-call results) and when a stored run is loaded,
so every reader of the record -- HTTP, the run store, the MCP tools -- sees the
same strict JSON. A non-finite float becomes ``None``, the value a browser's
``JSON.stringify`` writes for it. ``json_plain`` goes one step further for a
value a script hands back (event data and the run result): what ``json``
cannot write at all becomes its text. This module has no side effects on import.
"""

from __future__ import annotations

import json
import math
from typing import Any


def json_portable(value: Any) -> Any:
    """Return ``value`` with every non-finite float replaced by ``None``.

    Dicts, lists and tuples are walked recursively. A container holding no
    non-finite float is returned as the same object, so the common case copies
    nothing; a container that does is rebuilt (a tuple as a list, which is how
    ``json`` writes it anyway), and the caller's object is never mutated. Dict
    keys are left alone: ``json`` writes a float key as a quoted string, which
    is valid JSON.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        safe = {key: json_portable(item) for key, item in value.items()}
        if all(safe[key] is item for key, item in value.items()):
            return value
        return safe
    if isinstance(value, (list, tuple)):
        items = [json_portable(item) for item in value]
        if all(new is old for new, old in zip(items, value)):
            return value
        return items
    return value


def json_plain(value: Any) -> Any:
    """Return ``value`` as strict JSON, writing what ``json`` cannot as its text.

    ``json_portable`` first. A value ``json`` then writes as-is comes back as
    that same object, so a JSON value is untouched. Otherwise a set, a date or
    any other object becomes its ``str``, as the run store's ``default=str``
    already wrote it to disk, and a dict key that is not a string, number, bool
    or ``None`` (a tuple) becomes its ``str`` too, so the live snapshot and the
    record reloaded after a restart hold the same value. A mapping whose text
    key would collide with another key becomes its ``str`` whole, so no entry
    is dropped. An int past the interpreter's decimal digit limit
    (``sys.get_int_max_str_digits()``), as a value or as a key, becomes its
    hexadecimal text, which has no such limit and reads back with ``int(text, 16)``.
    """
    value = json_portable(value)
    try:
        json.dumps(value, allow_nan=False)
        return value
    except (TypeError, ValueError):
        return _plain(value)


# An int with fewer bits than this has under 640 decimal digits, and the interpreter
# accepts no digit limit below 640 (``sys.int_info.str_digits_check_threshold``), so
# ``json`` always writes it and the int needs no trial write.
_ALWAYS_WRITABLE_BITS = 2000


def _int_text(value: int) -> Any:
    """``value`` itself, or its hexadecimal text when ``json`` cannot write it.

    ``json`` writes an int in decimal, and the interpreter refuses that conversion
    past its digit limit (``10 ** 5000``). The hexadecimal form has no such limit and
    reads back with ``int(text, 16)``.
    """
    if value.bit_length() < _ALWAYS_WRITABLE_BITS:
        return value
    try:
        json.dumps(value)
    except ValueError:
        return hex(value)
    return value


def _text(value: Any) -> str:
    """``str(value)``, or a note naming the type when Python cannot build that text."""
    try:
        return str(value)
    except ValueError:
        # A container whose text would hold an int past the digit limit.
        return f"<{type(value).__name__} with a number too long to write>"


def _plain(value: Any) -> Any:
    if isinstance(value, int):
        return _int_text(value)
    if value is None or isinstance(value, (str, float)):
        return value
    if isinstance(value, dict):
        plain = {_plain_key(key): _plain(item) for key, item in value.items()}
        # A text key that collides with another key, as Python or as the JSON key
        # it is written as (the text "1" and the number 1 are both written "1"),
        # would drop a value, so the whole mapping becomes its text instead.
        written = json.loads(json.dumps(dict.fromkeys(plain, 0)))
        return plain if len(written) == len(value) else _text(value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return _text(value)


def _plain_key(key: Any) -> Any:
    if isinstance(key, int):
        return _int_text(key)
    return key if key is None or isinstance(key, (str, float)) else _text(key)
