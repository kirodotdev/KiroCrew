"""Credential values in files whose kind says where they are.

Helpers of ``snapshot_redact`` for a copy on its way off the host. The shared and
egress-only redactors match a name followed by ``:`` or ``=`` in any text. Some files put
the value elsewhere: a CSV or TSV column, a ``.pgpass`` field, a JSON member whose short
value that pattern passes. Which rule applies is chosen by the file's name, never guessed
from its text, so prose, scripts, logs and database values are not read this way.

A file in which nothing was found keeps its text exactly. One that does not parse is left
to the other redactors. No rule matches its own tag.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Iterator
from typing import Any

from kiro_crew.credential_patterns import AWS_KEY_ID

_TAG = "[REDACTED: credential]"
# The value of a password goes whatever its length; other names keep the floor below.
_PASSWORD_NAME = re.compile(r"(?i)(?:passwd|password|passphrase|pwd)(?:[-_ ]?confirm(?:ation)?)?$")
# The END of a column label or member name: "login_password" and "Secret access key" are
# credentials, "Token rotation" and "Access key ID", which holds a public one, are not.
_CREDENTIAL_NAME = re.compile(
    r"(?i)(?:api[-_ ]?key|secret[-_ ]?key|access[-_ ]?key|private[-_ ]?key|client[-_ ]?secret"
    r"|bot[-_ ]?token|auth[-_ ]?token|access[-_ ]?token|refresh[-_ ]?token|session[-_ ]?key"
    r"|signing[-_ ]?key|passwd|password|passphrase|credential|secret|token"
    r"|(?<![A-Za-z0-9-])pwd)(?:[-_ ]?confirm(?:ation)?)?$"
)
_MIN_SECRET_LEN = 12
# What a second column is commonly called; with it, line 1 is a header and not a pair.
_COLUMN_LABEL = re.compile(
    r"(?i)user(?:[-_ ]?name)?|login|account|e-?mail|url|uri|name|site|host|notes?|comments?"
    r"|title|type|2fa|t?otp|region|value|[a-z]+(?:_[a-z]+)+"
)
# An AWS access key ID is public, and the shared detector finds its secret by it.
_PUBLIC_KEY_ID = re.compile(AWS_KEY_ID)
# ``pwd`` is also a working directory.
_PATH = re.compile(r"^(?:[/~]|\.\.?(?:[/\\]|$)|[A-Za-z]:[\\/])")

# The fifth field of ``host:port:database:user:password``, a backslash escaping a colon.
_PGPASS_LINE = re.compile(r"(?m)^(?!#)((?:(?:[^:\\\r\n]|\\.)*:){4})([^\r\n]+)(?=\r?$)")
_PGPASS_NAMES = frozenset({".pgpass", "pgpass.conf"})
# A blank line or a spreadsheet's ``sep=`` line above the header. The two runs of blanks
# are never adjacent, so a file that opens with many of them is still read in one pass.
_LEAD_LINE = re.compile(r"[ \t]*(?:sep=([,;\t|])[ \t]*)?(?:\r\n|\n|\r)")
# Their member names are package names (``generate-password``), not credential names.
_PACKAGE_MANIFESTS = frozenset(
    {"package.json", "package-lock.json", ".package-lock.json", "npm-shrinkwrap.json"}
)


def _is_secret(name: str, value: str) -> bool:
    """Is *value*, held under the credential *name*, one to replace?"""
    if not value or value == _TAG or not _CREDENTIAL_NAME.search(name):
        return False
    if _PUBLIC_KEY_ID.fullmatch(value):
        return False
    if name.lower() == "pwd" and _PATH.match(value):
        return False
    if _PASSWORD_NAME.search(name):
        return True
    return len(value) >= _MIN_SECRET_LEN and not any(c.isspace() for c in value)


def _rows(text: str, delimiter: str) -> Iterator[list[tuple[int, int]]]:
    """Yield each record of *text* as the spans of its fields.

    The ``csv`` module gives no positions, and writing the file back through it would
    change the quoting of cells nothing was found in.
    """
    sep = re.escape(delimiter)
    field_re = re.compile(rf'([ ]*(?:"[^"]*(?:""[^"]*)*")?[^{sep}\r\n]*)({sep}|\r\n|\n|\r|$)')
    row: list[tuple[int, int]] = []
    pos = 0
    while pos < len(text):
        match = field_re.match(text, pos)
        assert match is not None  # every part of the pattern may be empty up to a separator
        row.append(match.span(1))
        pos = match.end()
        if match.group(2) != delimiter:
            yield row
            row = []
    if row:
        # The text ended on a delimiter, so the row still owes its last, empty field.
        yield [*row, (pos, pos)]


def _cell(text: str, span: tuple[int, int]) -> tuple[str, int, int]:
    """A field's value and where it sits, inside its quotes when it has them."""
    a, b = span
    raw = text[a:b]
    stripped = raw.strip()
    a += len(raw) - len(raw.lstrip())
    b = a + len(stripped)
    if len(stripped) > 1 and stripped[0] == stripped[-1] == '"':
        return stripped[1:-1].replace('""', '"'), a + 1, b - 1
    return stripped, a, b


def _delimited(text: str, delimiter: str) -> tuple[str, int]:
    """A CSV or TSV file: the first record is the header.

    A record of two fields whose first is a credential name is also read as ``name,value``,
    for a file without a header. Line 1 is read that way unless its second field is a common
    column label. The two readings only add to each other, so a wrong guess replaces a
    label and never leaves a value.
    """
    start = 1 if text.startswith("\ufeff") else 0
    while match := _LEAD_LINE.match(text, start):
        delimiter = match.group(1) or delimiter
        start = match.end()
    body = text[start:]
    rows = _rows(body, delimiter)
    first, following = next(rows, None), next(rows, None)
    header = [_cell(body, span)[0] for span in first or []]
    columns = {i: label for i, label in enumerate(header) if _CREDENTIAL_NAME.search(label)}
    spans: dict[int, int] = {}

    def judge(name: str, span: tuple[int, int]) -> None:
        value, a, b = _cell(body, span)
        if _is_secret(name, value):
            spans[a] = b

    records = (row for row in itertools.chain((first, following), rows) if row is not None)
    for number, row in enumerate(records):
        if number:
            for index, span in enumerate(row):  # the record's width, not the header's
                if index in columns:
                    judge(columns[index], span)
        if len(row) == 2:
            second = _cell(body, row[1])[0]
            if number or not (_COLUMN_LABEL.fullmatch(second) or _CREDENTIAL_NAME.search(second)):
                judge(_cell(body, row[0])[0], row[1])
    pieces: list[str] = []
    done = 0
    for a, b in sorted(spans.items()):
        pieces.append(body[done:a] + _TAG)
        done = b
    return text[:start] + "".join(pieces) + body[done:], len(spans)


# The strings and punctuation of a JSON document; numbers and literals are passed over.
_JSON_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[{}\[\]:,]')


def _json_document(text: str) -> tuple[str, int]:
    """A JSON file: each credential member's string, and ``auth`` inside ``auths``.

    Only those strings are rewritten, so numbers and layout stay as written.
    """
    bom = 1 if text.startswith("\ufeff") else 0
    try:
        json.loads(text[bom:])  # the walk below relies on a well-formed document
    except (ValueError, RecursionError):
        return text, 0
    # One entry per open object or list: [is an object, inside "auths", member name].
    stack: list[list[Any]] = []
    spans: list[tuple[int, int]] = []
    for match in _JSON_TOKEN.finditer(text, bom):
        token = match.group()
        top = stack[-1] if stack else None
        if token in ("{", "["):
            in_auths = top is not None and (top[1] or top[2] == "auths")
            stack.append([token == "{", in_auths, None])
        elif token in ("}", "]"):
            stack.pop()
        elif token == ",":
            if top is not None and top[0]:
                top[2] = None
        elif token != ":" and top is not None and top[0]:
            if top[2] is None:
                top[2] = json.loads(token)
                continue
            name, value = top[2], json.loads(token)
            registry = top[1] and name == "auth" and value not in ("", _TAG)
            if registry or _is_secret(name, value):
                spans.append(match.span())
    pieces: list[str] = []
    done = 0
    for a, b in spans:
        pieces.append(text[done:a] + f'"{_TAG}"')
        done = b
    return "".join(pieces) + text[done:], len(spans)


def scrub_file(filename: str, text: str) -> tuple[str, int]:
    """Apply the rule for the kind of file *filename* names. Returns (cleaned, found)."""
    name = filename.lower()
    if name.endswith(".csv"):
        return _delimited(text, ",")
    if name.endswith(".tsv"):
        return _delimited(text, "\t")
    if name.endswith(".json") and name not in _PACKAGE_MANIFESTS:
        return _json_document(text)
    if name in _PGPASS_NAMES:
        found = 0

        def fifth(match: re.Match[str]) -> str:
            nonlocal found
            if match.group(2) == _TAG:
                return match.group()
            found += 1
            return match.group(1) + _TAG

        return _PGPASS_LINE.sub(fifth, text), found
    return text, 0
