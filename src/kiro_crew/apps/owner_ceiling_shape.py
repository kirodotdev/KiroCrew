"""The ``ownerCeilings`` manifest grammar, and the values a declared field accepts.

An app whose own security decision rests on a setting only the owner may change (an
autonomy ceiling: how much the app may do on its own) declares the file that holds it,
and the fields the file carries, in ``app.json``::

    "ownerCeilings": [
      {
        "file": "my_app_policy.json",
        "title": "What My App may do on its own",
        "fields": [
          {"key": "mode", "label": "Most it may do", "type": "choice",
           "choices": [{"value": "observe", "label": "Only watch"},
                       {"value": "act", "label": "Act on its own"}]}
        ]
      }
    ]

The owner edits those fields on the app's page in core (``apps.owner_ceilings`` reads and
writes the file, ``apps.owner_ceilings_routes`` serves it). The app gets no write path:
it reads the file it declared, and nothing it sends can change it.

This module is the pure half: the declaration grammar (:func:`parse_declaration`), and
the check of a set of values against a declared field list (:func:`check_values`), used
both for what the owner submits and for what the file already holds. It reads no file.

**The fields.** Five types, each an ordinary form control, so the owner never edits
JSON: ``choice`` (one of the listed values), ``choices`` (any of them, stored as a
list), ``text`` (one line), ``pairs`` (name and value rows, stored as an object) and
``list`` (rows of the other four, stored as a list of objects). A ``list`` holds no
``list``.

**Empty is spelled one way.** A ``choice``, ``choices``, ``text`` or ``pairs`` with
nothing in it is stored as the key being absent, never as ``""``, ``[]`` or ``{}``; a
``list`` with no rows is stored as ``[]`` (and an absent key reads as no rows). So a
value this page could not have written, such as ``"actions": []`` where an app reads an
absent key differently from an empty list, is outside the declared shape: the page
shows it as a value it cannot edit rather than saving it back as a different one.
"""

from __future__ import annotations

import re
from typing import Any

MANIFEST_KEY = "ownerCeilings"

#: The declaration's caps. A ceiling is a handful of settings, not a document.
MAX_CEILINGS = 4
MAX_FIELDS = 16
MAX_ROW_FIELDS = 8
MAX_CHOICES = 32
TITLE_MAX_CHARS = 80
DESCRIPTION_MAX_CHARS = 500
LABEL_MAX_CHARS = 80
HELP_MAX_CHARS = 300

#: A ``text`` field's own cap, and the largest one a declaration may set.
TEXT_DEFAULT_MAX_CHARS = 256
TEXT_MAX_CHARS = 1024
#: A ``list`` or ``pairs`` field's row cap, and the largest one a declaration may set.
ROWS_DEFAULT_MAX = 20
ROWS_MAX = 100
#: A ``pairs`` row's own caps.
PAIR_NAME_MAX_CHARS = 128
PAIR_VALUE_MAX_CHARS = 512

FIELD_CHOICE = "choice"
FIELD_CHOICES = "choices"
FIELD_TEXT = "text"
FIELD_PAIRS = "pairs"
FIELD_LIST = "list"
FIELD_TYPES = (FIELD_CHOICE, FIELD_CHOICES, FIELD_TEXT, FIELD_PAIRS, FIELD_LIST)
_ROW_FIELD_TYPES = (FIELD_CHOICE, FIELD_CHOICES, FIELD_TEXT, FIELD_PAIRS)

#: A data-home file name: one segment, lowercase, ``.json``. The app-name prefix is
#: checked beside it (:func:`file_prefix`).
_FILE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,122}\.json")
_KEY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_CHOICE_VALUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}")
#: Control characters, which no form field holds and no label should carry.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def file_prefix(app_name: str) -> str:
    """The start every ceiling file of *app_name* carries: its name, ``-`` as ``_``, then ``_``.

    It binds a declared file to the app that declares it, the way a credential mask
    binds by directory: one app cannot declare another's file.
    """
    return app_name.replace("-", "_") + "_"


def is_ceiling_file_name(file: Any, app_name: str) -> bool:
    """Whether *file* is a ``.json`` data-home name, past *app_name*'s :func:`file_prefix`."""
    prefix = file_prefix(app_name)
    return (
        isinstance(file, str)
        and _FILE_RE.fullmatch(file) is not None
        and file.startswith(prefix)
        and len(file) > len(prefix) + len(".json")
    )


def _text_error(value: Any, where: str, cap: int, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        return f"{where} must be a non-empty string"
    if len(value) > cap:
        return f"{where} must be at most {cap} characters"
    if _CONTROL_RE.search(value):
        return f"{where} must not hold a control character"
    return ""


def _int_option(raw: dict[str, Any], key: str, default: int, cap: int, where: str) -> int | str:
    """The positive integer *raw[key]* (at most *cap*), *default* when absent, or an error."""
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
        return f"{where}.{key} must be a whole number from 1 to {cap}"
    return value


def _parse_choices(raw: Any, where: str) -> list[dict[str, str]] | str:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CHOICES:
        return f"{where}.choices must be a list of 1 to {MAX_CHOICES} choices"
    choices: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        at = f"{where}.choices[{index}]"
        if not isinstance(item, dict) or set(item) - {"value", "label"}:
            return f"{at} must be an object with value and label"
        value = item.get("value")
        if not isinstance(value, str) or not _CHOICE_VALUE_RE.fullmatch(value):
            return f"{at}.value must be 1 to 64 letters, digits or _.:/- characters"
        if value in seen:
            return f"{at}.value {value!r} is listed twice"
        error = _text_error(item.get("label"), f"{at}.label", LABEL_MAX_CHARS)
        if error:
            return error
        seen.add(value)
        choices.append({"value": value, "label": item["label"].strip()})
    return choices


_FIELD_KEYS = frozenset(
    {"key", "label", "help", "type", "required", "choices", "maxLength", "maxItems", "fields"}
)


def _parse_field(raw: Any, where: str, *, in_row: bool) -> dict[str, Any] | str:
    """One declared field, normalized (defaults filled), or the error that refuses it."""
    if not isinstance(raw, dict):
        return f"{where} must be an object"
    unknown = sorted(set(raw) - _FIELD_KEYS)
    if unknown:
        return f"{where} has unknown keys: {', '.join(unknown)}"
    key = raw.get("key")
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        return f"{where}.key must be 1 to 64 lowercase letters, digits or _.- characters"
    kind = raw.get("type")
    allowed = _ROW_FIELD_TYPES if in_row else FIELD_TYPES
    if not isinstance(kind, str) or kind not in allowed:
        return f"{where}.type must be one of {', '.join(allowed)}"
    for name, cap in (("label", LABEL_MAX_CHARS), ("help", HELP_MAX_CHARS)):
        error = _text_error(raw.get(name), f"{where}.{name}", cap, required=name == "label")
        if error:
            return error
    required = raw.get("required", False)
    if not isinstance(required, bool):
        return f"{where}.required must be true or false"
    field: dict[str, Any] = {"key": key, "label": raw["label"].strip(), "type": kind}
    if raw.get("help") is not None:
        field["help"] = raw["help"].strip()
    field["required"] = required
    options = {"choices", "maxLength", "maxItems", "fields"}
    wanted = {
        FIELD_CHOICE: {"choices"},
        FIELD_CHOICES: {"choices"},
        FIELD_TEXT: {"maxLength"},
        FIELD_PAIRS: {"maxItems"},
        FIELD_LIST: {"maxItems", "fields"},
    }[kind]
    stray = sorted((options - wanted) & set(raw))
    if stray:
        return f"{where}: a {kind} field takes no {', '.join(stray)}"
    if "choices" in wanted:
        choices = _parse_choices(raw.get("choices"), where)
        if isinstance(choices, str):
            return choices
        field["choices"] = choices
    if kind == FIELD_TEXT:
        max_length = _int_option(raw, "maxLength", TEXT_DEFAULT_MAX_CHARS, TEXT_MAX_CHARS, where)
        if isinstance(max_length, str):
            return max_length
        field["maxLength"] = max_length
    if kind in (FIELD_PAIRS, FIELD_LIST):
        max_items = _int_option(raw, "maxItems", ROWS_DEFAULT_MAX, ROWS_MAX, where)
        if isinstance(max_items, str):
            return max_items
        field["maxItems"] = max_items
    if kind == FIELD_LIST:
        fields = _parse_fields(raw.get("fields"), where, MAX_ROW_FIELDS, in_row=True)
        if isinstance(fields, str):
            return fields
        field["fields"] = fields
    return field


def _parse_fields(raw: Any, where: str, cap: int, *, in_row: bool) -> list[dict[str, Any]] | str:
    if not isinstance(raw, list) or not 1 <= len(raw) <= cap:
        return f"{where}.fields must be a list of 1 to {cap} fields"
    fields: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        field = _parse_field(item, f"{where}.fields[{index}]", in_row=in_row)
        if isinstance(field, str):
            return field
        if any(f["key"] == field["key"] for f in fields):
            return f"{where}.fields[{index}].key {field['key']!r} is declared twice"
        fields.append(field)
    return fields


_CEILING_KEYS = frozenset({"file", "title", "description", "fields"})


def _parse_ceiling(raw: Any, where: str, app_name: str) -> dict[str, Any] | str:
    if not isinstance(raw, dict):
        return f"{where} must be an object"
    unknown = sorted(set(raw) - _CEILING_KEYS)
    if unknown:
        return f"{where} has unknown keys: {', '.join(unknown)}"
    file = raw.get("file")
    if not is_ceiling_file_name(file, app_name):
        return (
            f"{where}.file must be a .json file name of the data home that starts with "
            f"{file_prefix(app_name)!r} (the app's name, '-' as '_')"
        )
    error = _text_error(raw.get("title"), f"{where}.title", TITLE_MAX_CHARS) or _text_error(
        raw.get("description"), f"{where}.description", DESCRIPTION_MAX_CHARS, required=False
    )
    if error:
        return error
    fields = _parse_fields(raw.get("fields"), where, MAX_FIELDS, in_row=False)
    if isinstance(fields, str):
        return fields
    ceiling: dict[str, Any] = {"file": file, "title": raw["title"].strip()}
    if raw.get("description") is not None:
        ceiling["description"] = raw["description"].strip()
    ceiling["fields"] = fields
    return ceiling


def parse_declaration(value: Any, app_name: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """``(ceilings, errors)`` for a manifest's ``ownerCeilings`` value.

    ``None`` declares nothing. Any error refuses the whole declaration (no ceiling
    is kept), so a manifest never installs with half of what its author wrote.
    """
    if value is None:
        return [], []
    if not isinstance(app_name, str) or not app_name:
        return [], [f"{MANIFEST_KEY} needs the app's name"]
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CEILINGS:
        return [], [f"{MANIFEST_KEY} must be a list of 1 to {MAX_CEILINGS} ceilings"]
    ceilings: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        ceiling = _parse_ceiling(item, f"{MANIFEST_KEY}[{index}]", app_name)
        if isinstance(ceiling, str):
            return [], [ceiling]
        if any(c["file"] == ceiling["file"] for c in ceilings):
            return [], [f"{MANIFEST_KEY}[{index}].file {ceiling['file']!r} is declared twice"]
        ceilings.append(ceiling)
    return ceilings, []


class ValuesRefused(ValueError):
    """A value set that does not fit its declared fields; the message names the field.

    ``key`` is the top-level declared key the refusal is about, when one is known, so a
    page can name the field by its label.
    """

    key = ""


def _empty(value: Any) -> bool:
    return value is None or value in ("", [], {})


def _check_text(value: Any, cap: int, where: str) -> str:
    if not isinstance(value, str):
        raise ValuesRefused(f"{where} must be text")
    value = value.strip()
    if len(value) > cap:
        raise ValuesRefused(f"{where} must be at most {cap} characters")
    if _CONTROL_RE.search(value):
        raise ValuesRefused(f"{where} must not hold a control character")
    return value


def _check_value(
    field: dict[str, Any], value: Any, where: str, enforce_required: bool = True
) -> Any:
    """*value* normalized for *field*, never empty; raises :class:`ValuesRefused`."""
    kind = field["type"]
    if kind == FIELD_CHOICE:
        allowed = [c["value"] for c in field["choices"]]
        if value not in allowed:
            raise ValuesRefused(f"{where} must be one of {', '.join(allowed)}")
        return value
    if kind == FIELD_CHOICES:
        allowed = [c["value"] for c in field["choices"]]
        if not isinstance(value, list) or any(v not in allowed for v in value):
            raise ValuesRefused(f"{where} must be a list of {', '.join(allowed)}")
        if len(set(value)) != len(value):
            raise ValuesRefused(f"{where} lists a choice twice")
        return list(value)
    if kind == FIELD_TEXT:
        return _check_text(value, field["maxLength"], where)
    if kind == FIELD_PAIRS:
        if not isinstance(value, dict) or len(value) > field["maxItems"]:
            raise ValuesRefused(
                f"{where} must hold at most {field['maxItems']} name and value rows"
            )
        pairs: dict[str, str] = {}
        for name, item in value.items():
            name = _check_text(name, PAIR_NAME_MAX_CHARS, f"{where} name")
            if not name:
                raise ValuesRefused(f"{where} has a row with no name")
            if name in pairs:
                raise ValuesRefused(f"{where} names {name!r} twice")
            pairs[name] = _check_text(item, PAIR_VALUE_MAX_CHARS, f"{where}[{name!r}]")
        return pairs
    if not isinstance(value, list) or len(value) > field["maxItems"]:
        raise ValuesRefused(f"{where} must hold at most {field['maxItems']} rows")
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(value):
        checked = check_values(
            field["fields"], row, where=f"{where}[{index}]", enforce_required=enforce_required
        )
        if not checked:
            raise ValuesRefused(f"{where}[{index}] is an empty row")
        rows.append(checked)
    return rows


def check_values(
    fields: list[dict[str, Any]],
    values: Any,
    *,
    where: str = "values",
    enforce_required: bool = True,
) -> dict[str, Any]:
    """*values* checked against *fields*: only declared keys, each value of its field's type.

    Returns the value set as it is stored: text trimmed, and every empty ``choice``,
    ``choices``, ``text`` or ``pairs`` left out (a ``list`` with no rows stays ``[]``).
    Raises :class:`ValuesRefused` for an undeclared key, a value of the wrong type or
    over its cap, a choice that is not listed, and, unless *enforce_required* is false, a
    required field left empty. ``required`` binds what the owner saves; a stored file
    without it is still shown, so the owner can fill it in.
    """
    if not isinstance(values, dict):
        raise ValuesRefused(f"{where} must be an object")
    declared = {f["key"]: f for f in fields}
    unknown = sorted(str(k) for k in values if k not in declared)
    if unknown:
        raise ValuesRefused(f"{where} holds undeclared fields: {', '.join(unknown)}")
    checked: dict[str, Any] = {}
    for key, field in declared.items():
        value = values.get(key)
        if field["type"] == FIELD_LIST:
            rows: list[Any] = (
                []
                if value is None
                else _check_value(field, value, f"{where}.{key}", enforce_required)
            )
            if enforce_required and field["required"] and not rows:
                raise ValuesRefused(f"{where}.{key} needs at least one row")
            if value is not None:
                checked[key] = rows
            continue
        if not _empty(value):
            value = _check_value(field, value, f"{where}.{key}", enforce_required)
        if _empty(value):
            if enforce_required and field["required"]:
                raise ValuesRefused(f"{where}.{key} is required")
            continue
        checked[key] = value
    return checked


def stored_values(fields: list[dict[str, Any]], document: dict[str, Any]) -> dict[str, Any]:
    """The declared fields' values in *document*, exactly as stored, or :class:`ValuesRefused`.

    Stricter than :func:`check_values` in two ways, both because the page shows these
    values and a save writes them back. A stored empty ``choice``, ``choices``, ``text``
    or ``pairs`` (``""`` or a blank string, ``[]``, ``{}``, ``null``) and a ``list``
    stored as ``null`` refuse, at the top level and inside a ``list`` row: this page
    never writes one, and an app may read it differently from an absent key. And a value
    :func:`check_values` would store differently refuses (a text, a pair name or a pair
    value with spaces around it): saving an unrelated field would otherwise rewrite it,
    and an app that compares it exactly would then match what it did not before. Looser
    on one: a required field the file lacks is not refused, because the file may already
    hold the app's other values and only this page can set the field. Every key the
    fields do not declare is ignored here; the writer keeps them in the file as they are.
    """
    checked: dict[str, Any] = {}
    for field in fields:
        key = field["key"]
        if key not in document:
            continue
        one = {key: document[key]}
        try:
            _refuse_stored_empties([field], one, "file")
            value = check_values([field], one, where="file", enforce_required=False).get(key)
            if value != document[key]:
                raise ValuesRefused(f"file.{key} holds a value this page would save differently")
        except ValuesRefused as exc:
            exc.key = key
            raise
        checked[key] = value
    return checked


def _refuse_stored_empties(
    fields: list[dict[str, Any]], values: dict[str, Any], where: str
) -> None:
    for field in fields:
        if field["key"] not in values:
            continue
        value = values[field["key"]]
        at = f"{where}.{field['key']}"
        blank = isinstance(value, str) and not value.strip()
        if value is None or (field["type"] != FIELD_LIST and (_empty(value) or blank)):
            raise ValuesRefused(f"{at} holds an empty value this page does not write")
        if field["type"] == FIELD_LIST and isinstance(value, list):
            for index, row in enumerate(value):
                if isinstance(row, dict):
                    _refuse_stored_empties(field["fields"], row, f"{at}[{index}]")


__all__ = [
    "FIELD_CHOICE",
    "FIELD_CHOICES",
    "FIELD_LIST",
    "FIELD_PAIRS",
    "FIELD_TEXT",
    "FIELD_TYPES",
    "MANIFEST_KEY",
    "ValuesRefused",
    "check_values",
    "file_prefix",
    "is_ceiling_file_name",
    "parse_declaration",
    "stored_values",
]
