"""Turn the value text ``kirocrew config set`` is given into the value it writes.

The parsers and refusals of ``cli_config``'s set path: the ``--value-base64``
decode, the JSON-array rule for a list-typed key, the scalar parser, the
control-character refusals with their retry lines, and the UTF-16/UTF-32 reason
for a user-JSON file. ``kiro_crew.cli_config`` imports these back, so callers keep
that import path.
"""

from __future__ import annotations

import base64
import json

from kiro_crew.user_json import wide_bom_reason


def _decode_value_base64(token: str) -> str:
    """The UTF-8 text a ``--value-base64`` token carries, or raise ``ValueError``.

    Strict standard Base64: an alphabet or padding error is refused rather than
    skipped, so a token a shell mangled never decodes to a different value. The empty
    token is valid and decodes to empty text.
    """
    try:
        raw = base64.b64decode(token, validate=True)
    except ValueError:  # binascii.Error is a ValueError
        raise ValueError("not valid standard Base64 (check the padding and alphabet)") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("the decoded bytes are not valid UTF-8 text") from None


def _wide_encoding_reason(error: Exception) -> str | None:
    """The repair reason when a user-JSON file failed because it is UTF-16 or UTF-32.

    Windows PowerShell 5.1's ``>`` saves UTF-16 with a mark, which fails the UTF-8
    decode, and the error carries the file's bytes. UTF-16 with no mark and only
    ASCII text decodes, NULs and all, and fails the JSON parse instead, whose error
    carries the text. ``None`` for every other failure, UTF-32 with no mark included:
    ``wide_bom_reason`` names only a marked one.
    """
    if isinstance(error, UnicodeDecodeError):
        return wide_bom_reason(error.object)
    if isinstance(error, json.JSONDecodeError):
        return wide_bom_reason(error.doc.encode("utf-8"))
    return None


def _is_list_key(key: str) -> bool:
    """True when *key* is declared ``array`` in the registry.

    The declaration is the authority (a wildcard path such as
    ``telegram.accounts.*.allowed_user_ids`` matches segment by segment). A key the
    registry does not know returns False: the base write path refuses an unknown
    key outright before this is consulted, so there is no reachable undeclared key
    for the loader-reset harm to apply to.
    """
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    parts = key.split(".")
    for entry in SCHEMA_REGISTRY:
        e_parts = entry.path.split(".")
        if len(e_parts) == len(parts) and all(
            e == "*" or e == p for e, p in zip(e_parts, parts, strict=True)
        ):
            return entry.type == "array"
    return False


def _parse_list_value(key: str, raw: str) -> list:
    """Parse *raw* as the value of the list-typed *key*, or raise ``ValueError``.

    Only a JSON array is accepted. The case that matters is the array whose quotes
    a shell removed (Windows PowerShell 5.1 delivers ``'["a","b"]'`` as ``[a,b]``):
    it is not JSON, so the scalar parser stored it as a string and the loader then
    dropped the whole field back to its default, un-trusting whatever the list
    held. No other spelling is guessed at: a list field's item type (``list[int]``
    for a Telegram user id, ``list[str]`` for a Slack one) is not known here, and a
    wrongly typed list is dropped the same way.

    An array with a control character in an item is refused too. Shells pass the
    backslashes of a typed Windows path through unchanged, and JSON reads the ``\\t``
    and ``\\b`` of ``["C:\\tools\\bin"]`` as a tab and a backspace, so the stored path
    is not the one typed. Most list settings hold paths, ids, names and hosts, where a
    control character is a typed escape; a value that needs one, such as a newline in
    a ``taskrunner.test_command`` script, is written with ``config edit`` or ``--file``.
    """
    text = raw.strip()
    try:
        loaded = json.loads(text)
    except ValueError:
        backslash = _doubled_backslashes_mend(raw)
        # repr doubles each backslash, which beside the advice to double them reads as
        # done, so that value is shown as typed, with only an unprintable character escaped.
        shown = (
            "'" + "".join(c if c.isprintable() else repr(c)[1:-1] for c in raw) + "'"
            if backslash
            else repr(raw)
        )
        hint = _list_hint(key, backslash=backslash)
        raise ValueError(f"expected a JSON array, got {shown}\n" + hint) from None
    if isinstance(loaded, list):
        for number, item in enumerate(loaded, start=1):
            if _holds_control_character(item):
                raise ValueError(
                    f"item {number} holds a control character (a JSON escape such as \\t)\n"
                    + _list_hint(key, backslash=True)
                    + _CONTROL_CHARACTER_EDIT_LINE
                )
        return loaded
    raise ValueError(
        f"expected a JSON array, got a JSON {type(loaded).__name__}\n" + _list_hint(key)
    )


_CONTROL_CHARACTER_EDIT_LINE = (
    "\n   A value that needs a tab or a newline is saved in config.json with kirocrew config edit."
)


def _escaped_control_error(key: str, raw: str, parsed: object) -> str | None:
    """The refusal of *raw* for *key*, not list-typed, when JSON put a control character in it.

    JSON refuses a raw control character inside a string, so one in a value read as
    JSON came from an escape: the ``\\t`` and ``\\n`` of a typed ``C:\\temp\\new.pem``,
    which a shell passes through unchanged (the list rule of ``_parse_list_value``).
    Text the parser kept as typed (*parsed* equals *raw*) is never refused: None.
    The retry example is an object for an object value, a JSON string otherwise.
    """
    if parsed == raw or not _holds_control_character(parsed):
        return None
    example = '{"NAME": "C:\\\\tools"}' if isinstance(parsed, dict) else '"C:\\\\tools"'
    return (
        "the value holds a control character (a JSON escape such as \\t)\n"
        + _list_hint(key, backslash=True, example=example)
        + _CONTROL_CHARACTER_EDIT_LINE
    )


def _holds_control_character(value: object) -> bool:
    """Whether a decoded JSON *value* has a character below U+0020 in any of its strings."""
    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if any(ord(char) < 0x20 for char in item):
                return True
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _doubled_backslashes_mend(raw: str) -> bool:
    """Whether *raw* is an accepted list value once each of its backslashes is doubled."""
    if "\\" not in raw:
        return False
    try:
        loaded = json.loads(raw.strip().replace("\\", "\\\\"))
    except ValueError:
        return False
    return isinstance(loaded, list) and not _holds_control_character(loaded)


def _list_hint(key: str, *, backslash: bool = False, example: str | None = None) -> str:
    """The retry lines for a refused list value: the forms that survive PowerShell.

    Both the example items (``["a","b"]``) and the key are rendered so that nothing
    the caller typed can break out of the retry line: the hint is printed for a
    human or an agent to paste into a shell, so a shell metacharacter in either
    would let the pasted command run something else. The items are a STATIC
    example; the key is shown verbatim only when it is a plain config dot-path
    (the only shape a real key has) and is replaced by a ``<key>`` placeholder
    otherwise, so a wildcard segment carrying ``;`` or a quote never reaches the
    shell. The task is to demonstrate the quoting that survives each shell, which
    a safe key and fixed items do.

    *backslash* asks for the backslash lines: in JSON a single backslash starts an
    escape, so their static example is ``["C:\\\\tools"]``, a path with each
    backslash doubled, and ``--value-base64`` is named as the other way to pass
    it. ``_parse_list_value`` asks for them for an item with a control character,
    which only an escape puts in a parsed string, and for a value that doubling
    each backslash makes an accepted list. Every other refusal gets the quote
    lines, the stripped-quote array of a doubled path (``[C:\\\\tools]``) included.
    *example* replaces the static array with another static JSON text, for
    ``_escaped_control_error``'s value that is not a list.
    """
    as_json = example or ('["C:\\\\tools"]' if backslash else '["a","b"]')
    escaped = as_json.replace('"', '\\"')
    safe_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.*-")
    safe_key = key if key and set(key) <= safe_chars else "<key>"
    prefix = f"kirocrew config set {safe_key}"
    retry = [
        f"     PowerShell 7.3+, sh:    {prefix} '{as_json}'",
        f"     Windows PowerShell 5.1: {prefix} '{escaped}'",
    ]
    if backslash:
        return "\n".join(
            [
                "   Nothing was written. In JSON a backslash starts an escape (\\t is a tab), so",
                "   write each backslash in a path twice. Retry with:",
                *retry,
                "   or give that JSON as Base64 in one attached argument: --value-base64=<token>",
            ]
        )
    return "\n".join(
        [
            "   Nothing was written. A shell may have stripped the quotes of a JSON array",
            "   (Windows PowerShell 5.1 does), leaving [a,b], which is not JSON. Retry with:",
            *retry,
        ]
    )


def _parse_value(raw: str) -> object:
    """Parse a CLI value string into the appropriate Python type."""
    if raw.lower() == "true":
        return True
    if raw.lower() == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        return json.loads(raw)
    except ValueError:
        pass
    return raw
