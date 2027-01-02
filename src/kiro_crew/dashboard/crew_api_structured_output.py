"""``text.format: json_schema`` on ``POST /v1/responses``: a turn's answer as data.

The gateway does not ask the agent to write JSON in its reply and hope. It gives the
turn's session one tool of its own, ``submit_result`` on ``kirocrew-core``
(``mcp_tools.catalog.result``), whose input schema is the schema the request sent:

1. The request's format is checked whole before the turn runs (:func:`parse_format`):
   a name, and a schema inside the subset the gateway can check, or ``400``.
2. The format is kept on the turn's session (:func:`attach`). The session's tool policy
   answers the tool's descriptor (:func:`with_result_tool`), so that session alone
   lists the tool, and the turn's prompt ends with a line that says to call it
   (:func:`instruction`).
3. The agent calls the tool. Its arguments reach the gateway on
   ``POST /api/crew-api/turn-result`` (``handlers.crew_api_turn_result``), and
   :func:`submit` checks them against the schema. Arguments that do not match are
   answered with what is wrong, as the tool's error, so the agent can call again in
   the same turn; the last arguments that match are the turn's result.
4. A turn that ends without a result is asked once more (:data:`NUDGE`). One that
   still has none is answered ``incomplete``, reason :data:`MISMATCH`. The result is
   the reply text, as JSON (:func:`output_text`).

``strict`` is accepted as the request sends it and changes nothing: the result is
always checked.
"""

from __future__ import annotations

import copy
import inspect
import json
import math
import re
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew.dashboard.crew_api_response_records import MAX_REPLY_BYTES
from kiro_crew.dashboard.openai_compat import _redact
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL, descriptor
from kiro_crew.permission_floor import ApprovalWithdrawn
from kiro_crew.validation import (
    _JSON_SCHEMA_TYPES,
    _MCP_ARGS_MAX_STRING,
    _PATTERN_MAX_LEN,
    ValidationError,
    _reject_malformed_keyword_shapes,
    _reject_unsupported_keywords,
    validate_mcp_tool_arguments,
)

#: ``incomplete_details.reason`` of a turn that ended without a result.
MISMATCH: Final = "output_schema_mismatch"

#: The contract's bounds on the schema (``CreateResponseRequest``, ``text.format``).
MAX_SCHEMA_DEPTH: Final = 5
MAX_SCHEMA_PROPERTIES: Final = 100
#: The most UTF-8 bytes the schema and the description may take together, as JSON.
#: Every tool server of the session keeps them for the session's life
#: (``mcp_shared_policy._result_tool_by_session``). shortcut: 64 KiB is the request
#: body limit the gateway's internal routes take (``_shared_request_body``), chosen
#: without a measured schema; raise it when a real schema needs more.
MAX_FORMAT_BYTES: Final = 64 * 1024
_NAME_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FORMAT_FIELDS: Final = frozenset({"type", "name", "schema", "description", "strict"})


class FormatRefused(ValueError):
    """A ``json_schema`` format this gateway does not run; answered ``400``."""


@dataclass(frozen=True)
class ResultFormat:
    """The ``json_schema`` format a request sent, checked."""

    name: str
    schema: dict[str, Any]
    validation_schema: dict[str, Any]
    description: str = ""


@dataclass
class ResultTurn:
    """One turn that wants its answer as data: the format, and the result so far."""

    format: ResultFormat
    #: The last arguments that matched the schema, or ``None``.
    result: dict[str, Any] | None = field(default=None)
    #: Whether the turn now running on the session is the request's own, as
    #: ``turn_credit_cap.started`` set it when that turn began. Under a cap a message that
    #: runs after the request's turn on the same session is not, and its result is refused.
    #: shortcut: without a cap every turn on the session may write it, as before; telling
    #: the request's own turns apart there needs the continuation marks a cap keeps.
    writer_is_request: bool = True
    #: Whether the request can still start its one more attempt: a Stop pressed between
    #: the two then stops something, though no turn runs (:func:`claim_stop`).
    may_ask_again: bool = True
    #: The engine cancelled the request's turn and it was continued once: that was its one
    #: more attempt.
    cancel_continued: bool = False
    #: Whether such a Stop was taken: no attempt starts and no result is kept after it.
    stopped: bool = False
    #: The number of the call :attr:`result` came with (:func:`submit`).
    kept_call: int = 0
    #: Held while :attr:`result` or :attr:`stopped` is written: two calls can be checked
    #: at once, and one while a Stop is pressed.
    lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)
    #: What the request came in on: its ``crew_api_grant_turn.GrantTurn``, the credential
    #: of an ``owner_remote`` grant, or ``None`` for the owner's own. The turn's result
    #: call is approved only while that lets it run (:func:`approve_result_call`).
    grant: Any = None


_Turns = weakref.WeakKeyDictionary[Any, ResultTurn]
#: Each result turn, by the session it runs on. Weak keys: an entry goes with its session.
_TURNS: _Turns = weakref.WeakKeyDictionary()  # process-cache-ok: weak keys go with sessions


#: The keywords whose value is one subschema. ``properties`` maps names to subschemas
#: and is walked apart.
_SUBSCHEMA_KEYWORDS = ("items", "additionalProperties")


#: Python's flag for ASCII ``\\d`` and ``\\w``, as an ECMAScript pattern reads them.
_ASCII_FLAG: Final = "(?a)"


#: What an ECMAScript ``.`` matches: any character but a line terminator. Python's
#: ``.`` also matches CR, U+2028 and U+2029.
_ANY_BUT_LINE_END: Final = "[^\n\r\u2028\u2029]"


#: The members of an ECMAScript ``\\s``: its WhiteSpace and LineTerminator
#: characters. Python's ``\\s`` under ``(?a)`` is only ``[ \\t\\n\\r\\f\\v]``.
_SPACES: Final = "\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


class _UnsupportedPattern(ValueError):
    """A ``pattern`` outside the ECMAScript subset that Python re, under ``(?a)``, reads
    as ECMAScript without the ``u`` flag does (:func:`_as_ecmascript`). The message
    names the construct."""


#: What an ECMAScript ``\\B`` matches. Python's ``\\B`` does not match an empty string.
_NOT_WORD_BOUNDARY: Final = "(?!\\b)"


#: The escapes of one character or one set, outside a character class and inside,
#: that mean the same in both dialects once ``\\s`` and ``\\S`` are rewritten. ``\\b``
#: is a word boundary outside a class and a backspace inside.
_CHAR_ESCAPES: Final = frozenset("tnrfv")
_IDENTITY_ESCAPES: Final = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_HEX: Final = frozenset("0123456789abcdefABCDEF")
_DIGITS: Final = frozenset("0123456789")
#: A ``{`` that is a quantifier: ``{n}``, ``{n,}`` or ``{n,m}``, decimal digits only.
_BRACES_RE: Final = re.compile(r"\{[0-9]+(?:,[0-9]*)?\}")
#: A named group, its name an ASCII identifier Python can also read.
_NAMED_GROUP_RE: Final = re.compile(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>")
#: The group openers kept as they are; each says whether it is a lookaround, which
#: no quantifier may follow.
_GROUP_OPENERS: Final = (
    ("(?:", False),
    ("(?<=", True),
    ("(?<!", True),
    ("(?=", True),
    ("(?!", True),
)
#: Class members written escaped: ``[`` and a doubled ``&``, ``|`` or ``~`` make
#: Python warn of nested sets and set operations, and a ``-`` that is no range's
#: operator is a literal in both dialects only escaped (:func:`_char_class`).
_ESCAPED_IN_CLASS: Final = frozenset("-[&|~")


def _literal(char: str) -> str:
    """*char*, a pattern character read as itself in both dialects; refuse one
    ECMAScript without the ``u`` flag reads as two UTF-16 code units, or one."""
    if ord(char) > 0xFFFF or 0xD800 <= ord(char) <= 0xDFFF:
        raise _UnsupportedPattern("pattern has a character outside the Basic Multilingual Plane")
    return char


def _escape(pattern: str, at: int, *, in_class: bool) -> tuple[str, str, int]:
    """Read the escape at ``pattern[at]``, a ``\\``: its Python text, its kind
    (``"char"``, ``"set"`` or, outside a class, ``"assert"`` for ``\\b`` and ``\\B``)
    and where the pattern goes on. Any escape not in the supported subset is refused,
    back-references among them: ECMAScript matches one to a group that took no part,
    or was reset by its quantifier, as empty, and Python fails it."""
    if at + 1 == len(pattern):
        raise _UnsupportedPattern("pattern ends in a lone \\")
    char = pattern[at + 1]
    end = at + 2
    if char in "dDwW":
        return "\\" + char, "set", end
    if char == "s":
        return (_SPACES if in_class else f"[{_SPACES}]"), "set", end
    if char == "S":
        if in_class:
            raise _UnsupportedPattern("pattern has \\S inside a character class")
        return f"[^{_SPACES}]", "set", end
    if char == "b":
        return "\\b", "char" if in_class else "assert", end
    if char == "B" and not in_class:
        return _NOT_WORD_BOUNDARY, "assert", end
    if char in _CHAR_ESCAPES or char in _IDENTITY_ESCAPES:
        return "\\" + char, "char", end
    if char == "0" and pattern[end : end + 1] not in _DIGITS:
        return "\\0", "char", end
    if char in "xu":
        width = 2 if char == "x" else 4
        digits = pattern[end : end + width]
        if len(digits) != width or not _HEX.issuperset(digits):
            raise _UnsupportedPattern(f"pattern has a \\{char} without {width} hex digits")
        if 0xD800 <= int(digits, 16) <= 0xDFFF:
            raise _UnsupportedPattern("pattern has a \\u escape of a UTF-16 surrogate")
        return pattern[at : end + width], "char", end + width
    if char in _DIGITS:
        raise _UnsupportedPattern(f"pattern has the back-reference or octal escape \\{char}")
    raise _UnsupportedPattern(f"pattern has the escape \\{char}")


def _char_class(pattern: str, at: int) -> tuple[str, int]:
    """Read the character class at ``pattern[at]``, a ``[``: its Python text and where
    the pattern goes on.

    Both dialects read the members left to right: a member, then, when a ``-`` and
    another member follow, a range of the two. ECMAScript without the ``u`` flag
    reads a range with a set escape (``\\d \\D \\w \\W \\s``) at either end as both
    members and a literal ``-``; Python refuses it, and would read the expanded
    ``\\s`` as ranges with its neighbours. So such a ``-`` is written ``\\-``, as is
    every ``-`` that is no range's operator, and ``[``, ``&``, ``|`` and ``~``
    (``_ESCAPED_IN_CLASS``). ``\\S`` inside a class is refused, and so is a ``]``
    that opens one: ECMAScript reads ``[]`` as matching nothing and ``[^]`` as any
    character, Python as a literal ``]``."""
    end = at + 1
    negated = pattern[end : end + 1] == "^"
    end += negated
    if pattern[end : end + 1] == "]":
        raise _UnsupportedPattern("pattern has [] or [^]")
    #: Each member as (Python text, kind); kind ``"dash"`` is a raw ``-``.
    members: list[tuple[str, str]] = []
    while True:
        if end == len(pattern):
            raise _UnsupportedPattern("pattern has a [ that is not closed")
        char = pattern[end]
        if char == "]":
            break
        if char == "\\":
            text, kind, end = _escape(pattern, end, in_class=True)
            members.append((text, kind))
            continue
        if char == "-":
            members.append(("\\-", "dash"))
        else:
            text = _literal(char)
            members.append(("\\" + text if text in _ESCAPED_IN_CLASS else text, "char"))
        end += 1
    out = ["[^" if negated else "["]
    index = 0
    while index < len(members):
        first, first_kind = members[index]
        if index + 2 < len(members) and members[index + 1][1] == "dash":
            last, last_kind = members[index + 2]
            operator = "\\-" if "set" in (first_kind, last_kind) else "-"
            out.append(first + operator + last)
            index += 3
        else:
            out.append(first)
            index += 1
    out.append("]")
    return "".join(out), end + 1


def _as_ecmascript(pattern: str) -> str:
    """*pattern*, an ECMAScript pattern without the ``u`` flag, as a Python re pattern
    that reads the same under ``(?a)``; or :class:`_UnsupportedPattern` when it has a
    construct outside the supported subset.

    The subset is an allowlist. Outside a character class: literal characters (but
    none past U+FFFF), ``^ $ . |``; groups ``( (?: (?= (?! (?<= (?<!`` and
    ``(?<name>`` (written ``(?P<name>``) with an ASCII name; the quantifiers ``* + ?``
    and ``{n} {n,} {n,m}``, each maybe lazy, after something to repeat (no lookaround)
    and before no other quantifier; and the escapes ``\\d \\D \\w \\W \\s \\S \\b \\B
    \\t \\n \\r \\f \\v``, ``\\xHH``, ``\\uHHHH`` (no surrogate), ``\\0`` before no digit
    and ``\\`` before ASCII punctuation (:func:`_escape`). A stray ``]`` or ``}`` is a
    literal in both dialects and stays. Inside a class, the members of
    :func:`_char_class`.

    Python's ``$`` also matches before a final newline; ECMAScript's, without the
    multiline flag, only at the end: each is written ``\\Z``. Python's ``.`` also
    matches CR, U+2028 and U+2029; ECMAScript's, without the dotAll flag, none of the
    line terminators: each is written ``_ANY_BUT_LINE_END``. Each ``\\s`` and ``\\S``
    becomes a class of ``_SPACES``, and each ``\\B`` ``_NOT_WORD_BOUNDARY``."""
    out: list[str] = []
    #: Each open group: whether it is a lookaround.
    groups: list[bool] = []
    #: Whether a quantifier here has something to repeat.
    repeatable = False
    at = 0
    while at < len(pattern):
        char = pattern[at]
        if char == "\\":
            text, kind, at = _escape(pattern, at, in_class=False)
            out.append(text)
            repeatable = kind != "assert"
        elif char == "[":
            text, at = _char_class(pattern, at)
            out.append(text)
            repeatable = True
        elif char == "(":
            opener = next((o for o in _GROUP_OPENERS if pattern.startswith(o[0], at)), None)
            named = _NAMED_GROUP_RE.match(pattern, at)
            if opener is not None:
                out.append(opener[0])
                groups.append(opener[1])
                at += len(opener[0])
            elif named is not None:
                out.append(f"(?P<{named.group(1)}>")
                groups.append(False)
                at = named.end()
            elif pattern.startswith("(?", at):
                raise _UnsupportedPattern(f"pattern has the group {pattern[at:at + 3]}")
            else:
                out.append("(")
                groups.append(False)
                at += 1
            repeatable = False
        elif char == ")":
            if not groups:
                raise _UnsupportedPattern("pattern has a ) that closes no group")
            repeatable = not groups.pop()
            out.append(")")
            at += 1
        elif char in "*+?{":
            braces = _BRACES_RE.match(pattern, at)
            if char == "{" and braces is None:
                raise _UnsupportedPattern(
                    "pattern has a { that does not start a quantifier {n}, {n,} or {n,m}"
                )
            end = braces.end() if braces is not None else at + 1
            if not repeatable:
                raise _UnsupportedPattern(f"pattern has {pattern[at:end]} with nothing to repeat")
            end += pattern[end : end + 1] == "?"
            if pattern[end : end + 1] in ("*", "+", "?") or _BRACES_RE.match(pattern, end):
                raise _UnsupportedPattern(
                    f"pattern has {pattern[at:end + 1]}, a quantifier after a quantifier"
                )
            out.append(pattern[at:end])
            repeatable = False
            at = end
        else:
            if char == "$":
                out.append("\\Z")
            elif char == ".":
                out.append(_ANY_BUT_LINE_END)
            else:
                out.append(char if char in "^|" else _literal(char))
            repeatable = char not in "^$|"
            at += 1
    if groups:
        raise _UnsupportedPattern("pattern has a ( that is not closed")
    return "".join(out)


def _validation_schema(schema: Any, *, max_depth: int, max_properties: int) -> dict[str, Any]:
    """Check a whole schema and return its form for the Python validator.

    ``validation.validate_mcp_tool_arguments`` judges only the subschemas a value reaches, so a
    keyword it does not enforce in a branch no value took is never seen. A caller that
    must refuse such a schema up front, before a value exists, walks it here: every
    subschema keeps to the enforced subset and has the right shapes, the root is an
    object schema, nesting is at most *max_depth* levels (the root is level 1, and each
    ``properties``, ``items`` and ``additionalProperties`` step adds one), the schema
    names at most *max_properties* properties in all, and each ``pattern`` is short
    enough to be evaluated (``_PATTERN_MAX_LEN``) and compiles. A subschema that lists
    ``properties`` and sets no ``additionalProperties`` gets ``true``, as JSON Schema
    reads it.
    """
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValidationError("schema", 'the root must be an object schema ("type": "object")')
    named = 0

    def walk(node: Any, path: str, depth: int) -> dict[str, Any] | bool:
        nonlocal named
        if not isinstance(node, (bool, dict)):
            raise ValidationError(path, "a subschema must be an object or a boolean")
        if depth > max_depth:
            raise ValidationError(path, f"nests deeper than {max_depth} levels")
        if isinstance(node, bool):
            return node
        _reject_unsupported_keywords(node, path)
        _reject_malformed_keyword_shapes(node, path)
        # The shape check above already refuses a non-integer or bool bound.
        for keyword in ("minLength", "maxLength", "minItems", "maxItems"):
            if keyword in node and node[keyword] < 0:
                raise ValidationError(path, f"{keyword} must be a non-negative integer")
        declared = node.get("type")
        if declared == []:
            raise ValidationError(path, "a type list must name at least one type")
        for type_name in declared if isinstance(declared, list) else [declared]:
            if type_name is not None and type_name not in _JSON_SCHEMA_TYPES:
                raise ValidationError(path, f"type {type_name!r} is not a JSON Schema type")
        checked = dict(node)
        pattern = node.get("pattern")
        if isinstance(pattern, str):
            if len(pattern) > _PATTERN_MAX_LEN:
                raise ValidationError(path, f"pattern is longer than {_PATTERN_MAX_LEN} characters")
            min_length = node.get("minLength")
            if isinstance(min_length, int) and min_length > _MCP_ARGS_MAX_STRING:
                raise ValidationError(
                    path,
                    f"minLength asks for more than the {_MCP_ARGS_MAX_STRING} characters a "
                    "string of a result may hold",
                )
            # shortcut: an allowlisted subset of ECMAScript (no `u` flag), rewritten for
            # Python re (`_as_ecmascript`), not a full ECMAScript engine; a pattern
            # outside it is refused. Use one when the API needs the full dialect.
            try:
                checked_pattern = _ASCII_FLAG + _as_ecmascript(pattern)
            except _UnsupportedPattern as unsupported:
                raise ValidationError(path, f"{unsupported}, which is not supported") from None
            if len(checked_pattern) > _PATTERN_MAX_LEN:
                raise ValidationError(
                    path,
                    f"pattern is longer than {_PATTERN_MAX_LEN - len(_ASCII_FLAG)} characters "
                    f"once rewritten for ECMAScript semantics (each $ counts as 2, "
                    f"each . as {len(_ANY_BUT_LINE_END)}, each \\s as {len(_SPACES) + 2}, "
                    f"each \\S as {len(_SPACES) + 3}, each \\B as {len(_NOT_WORD_BOUNDARY)}, "
                    f"each (?<name> as one more, and each [, &, |, ~ and - that is no "
                    f"range's inside a character class as 2)",
                )
            try:
                re.compile(checked_pattern)
            # ValueError: a flag beside the ASCII flag added above; _as_ecmascript already
            # refuses inline flags, so this is a guard.
            except (re.error, ValueError, OverflowError, RecursionError):
                raise ValidationError(path, "pattern is not a valid regular expression") from None
            checked["pattern"] = checked_pattern
        properties = node.get("properties")
        if isinstance(properties, dict):
            named += len(properties)
            if named > max_properties:
                raise ValidationError(path, f"names more than {max_properties} properties")
            checked["properties"] = {
                key: walk(sub, f"{path}.properties.{key}", depth + 1)
                for key, sub in properties.items()
            }
            # JSON Schema accepts a property that is not listed unless
            # additionalProperties says otherwise; the MCP validator refuses it.
            checked.setdefault("additionalProperties", True)
        for keyword in _SUBSCHEMA_KEYWORDS:
            if isinstance(node.get(keyword), (bool, dict)):
                checked[keyword] = walk(node[keyword], f"{path}.{keyword}", depth + 1)
        return checked

    checked = walk(schema, "schema", 1)
    assert isinstance(checked, dict)  # the root must be an object schema
    return checked


#: How deep any value in a format may nest, annotations included: the schema's own
#: levels are bounded tighter by :data:`MAX_SCHEMA_DEPTH`. shortcut: a bound on the
#: copy and the walk, not a measured need; raise it when a real schema needs more.
_MAX_JSON_DEPTH: Final = 32


def _nests_deeper_than(value: Any, limit: int) -> bool:
    """Whether *value* nests arrays and objects deeper than *limit*. Iterative: a value
    deep enough to matter is one a recursive walk could not finish."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, (dict, list)):
            if depth > limit:
                return True
            items = node.values() if isinstance(node, dict) else node
            stack.extend((item, depth + 1) for item in items)
    return False


#: The most pattern checks of one result: each different string under a ``pattern`` is
#: matched in a child process of its own.
#: shortcut: 200 bounds the subprocess pattern checks of one call, chosen without a
#: measured need; raise it with a measured cost.
MAX_PATTERN_CHECKS: Final = 200

#: How long one call's checks may take, from its arrival at the gateway, the wait for a
#: worker included. The tool waits 30 seconds for its answer (``mcp_tools.result.WAIT_SECS``),
#: so the agent is told what became of its result.
CHECK_SECS: Final = 20.0

_OUT_OF_TIME: Final = (
    f"the result was not checked within {CHECK_SECS:g} seconds, so it was not kept. Call "
    f"{RESULT_TOOL} again, with fewer or shorter strings where the schema has a pattern"
)

_now = time.monotonic


def parse_format(given: dict[str, Any]) -> ResultFormat:
    """*given*, a ``text.format`` whose ``type`` is ``json_schema``, or :class:`FormatRefused`."""
    unknown = sorted(str(key) for key in given if key not in _FORMAT_FIELDS)
    if unknown:
        raise FormatRefused(f"text.format does not take {', '.join(unknown)}")
    name = given.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise FormatRefused(
            "text.format.name must be 1 to 64 letters, digits, underscores or hyphens"
        )
    description = given.get("description", "")
    if not isinstance(description, str):
        raise FormatRefused("text.format.description must be a string")
    strict = given.get("strict", True)
    if not isinstance(strict, bool):
        raise FormatRefused("text.format.strict must be a boolean")
    schema = given.get("schema")
    if _nests_deeper_than(schema, _MAX_JSON_DEPTH):
        raise FormatRefused(f"text.format.schema nests deeper than {_MAX_JSON_DEPTH} levels")
    try:
        checked = _validation_schema(
            schema, max_depth=MAX_SCHEMA_DEPTH, max_properties=MAX_SCHEMA_PROPERTIES
        )
    except ValidationError as refused:
        raise FormatRefused(f"text.format.{refused.field}: {refused.message}") from None
    assert isinstance(schema, dict)  # _validation_schema refuses any other root
    try:
        encoded = json.dumps([schema, description], allow_nan=False).encode("utf-8")
    except ValueError:
        raise FormatRefused("text.format.schema holds a number JSON cannot write") from None
    if len(encoded) > MAX_FORMAT_BYTES:
        raise FormatRefused(
            f"text.format.schema and text.format.description take more than "
            f"{MAX_FORMAT_BYTES} bytes together"
        )
    return ResultFormat(
        name,
        copy.deepcopy(schema),
        copy.deepcopy(checked),
        description,
    )


def instruction(result_format: ResultFormat) -> str:
    """The line that ends the prompt of a turn that wants *result_format*."""
    return (
        f"The app that sent this turn wants its answer as data named {result_format.name}. "
        f"When you have the answer, call the tool {RESULT_TOOL} (on kirocrew-core) with it "
        "as the arguments. They must match the tool's input schema. Your text reply is "
        "not passed to the app."
    )


_INSTRUCTION_END_RE: Final = re.compile(
    r"\n\n"
    + re.escape(instruction(ResultFormat("NAME", {}, {}))).replace("NAME", _NAME_RE.pattern)
    + r"\Z"
)


def without_instruction(prompt: str) -> str:
    """*prompt*, a kept row's text, without the :func:`instruction` that ends it.

    A regenerated turn is not given the tool that line names."""
    return _INSTRUCTION_END_RE.sub("", prompt)


#: The prompt of the one more turn a turn that ended without a result is given.
NUDGE: Final = (
    f"You ended the turn without calling {RESULT_TOOL}. The app needs the answer as "
    f"data: call {RESULT_TOOL} (on kirocrew-core) now, with arguments that match its "
    "input schema, and then end the turn."
)


def attach(slot: Any, result_format: ResultFormat, grant: Any = None) -> ResultTurn:
    """Keep *result_format* on the turn's *slot*, before the turn starts. *grant* is
    :attr:`ResultTurn.grant`."""
    turn = _TURNS[slot] = ResultTurn(result_format, grant=grant)
    return turn


def detach(slot: Any) -> None:
    """Forget *slot*'s result turn: its request has its answer."""
    try:
        _TURNS.pop(slot, None)
    except TypeError:
        pass


def turn_of(slot: Any) -> ResultTurn | None:
    """The result turn *slot* runs, or ``None``."""
    try:
        return _TURNS.get(slot)
    except TypeError:  # an object no weak reference can name runs no result turn
        return None


def claim_stop(slot: Any) -> bool:
    """Take a Stop pressed while no turn of *slot* runs, when its request would still start
    one more attempt: that attempt then never starts. True for the first such press only."""
    turn = turn_of(slot)
    if turn is None:
        return False
    with turn.lock:
        if not turn.may_ask_again or turn.stopped or turn.result is not None:
            return False
        turn.stopped = True
    return True


def with_result_tool(policy: dict[str, Any] | None, slot: Any) -> dict[str, Any] | None:
    """*policy*, a session tool policy answer, with the result tool of *slot*'s turn.

    Unchanged (``None`` included) for a session that runs no result turn."""
    turn = turn_of(slot) if slot is not None else None
    if turn is None or not turn.writer_is_request:
        return policy
    tool = descriptor(turn.format.name, turn.format.schema, turn.format.description)
    return {**(policy or {}), "result_tool": tool}


#: What :func:`submit` answers for a result that redaction changed past its schema.
_MASKED: Final = (
    "the result holds text that Kiro Crew masks before it leaves (a credential or "
    "a link that could carry data out), and the masked result {what}. Leave that "
    "text out of the result"
)


class _KeyMasked(ValueError):
    """Redaction changed a property name: the result cannot keep its shape."""


def _redacted(value: Any) -> Any:
    """*value* with every string in it redacted as reply text is, names included."""
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, list):
        return [_redacted(item) for item in value]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _redact(key) != key:
                raise _KeyMasked
            out[key] = _redacted(item)
        return out
    return value


class _BoundReached(ValidationError):
    """A result's check ended at one of its bounds, so it gives no verdict."""


def _bounds(deadline: float) -> Callable[[str, int], None]:
    """What the checks of one call ask before each pattern: their bounds, on time and on
    number, which counts the pattern verdicts those checks share."""

    def before(path: str, ran: int) -> None:
        if ran >= MAX_PATTERN_CHECKS:
            raise _BoundReached(
                path,
                f"a result may take at most {MAX_PATTERN_CHECKS} pattern checks, one for each "
                "different string under a pattern",
            )
        if _now() >= deadline:
            raise _BoundReached(path, _OUT_OF_TIME)

    return before


def submit(
    turn: ResultTurn, arguments: Any, *, call: int = 0, deadline: float = math.inf
) -> str | None:
    """Keep *arguments* as *turn*'s result; what is wrong with them, or ``None``.

    What the agent sent is checked against the schema first. The result kept is the one
    that leaves the gateway, each string in it redacted as reply text is; when that
    changes it, it is checked too, so the answer always matches the schema. Blocking:
    a schema ``pattern`` is matched in a child process.

    *call* numbers the calls in the order they came: one never replaces the result of
    a later one, however long its own check took. Past *deadline*, a time of
    ``time.monotonic``, nothing is kept."""
    if not turn.writer_is_request:
        return "this turn asked for no result"
    # The copy and the check below both recurse, so the depth is bounded here first,
    # without recursion.
    if _nests_deeper_than(arguments, _MAX_JSON_DEPTH):
        return f"arguments: nests deeper than {_MAX_JSON_DEPTH} levels"

    bounds = _bounds(deadline)
    # Both checks below share the verdicts, so a string that masking leaves alone is
    # matched, and counted toward the limit, once.
    matched: dict[tuple[str, str], bool | None] = {}

    def problem(value: Any) -> ValidationError | None:
        # On a copy: the validator turns an integral float in an ``integer`` slot into
        # an int in place, and ``int(1e23)`` is not the number the agent sent. The
        # result kept is the agent's own decoded value.
        try:
            validate_mcp_tool_arguments(
                copy.deepcopy(value),
                turn.format.validation_schema,
                pattern_value_len=_MCP_ARGS_MAX_STRING,
                before_pattern=bounds,
                matched=matched,
            )
        except ValidationError as wrong:
            return wrong
        return None

    # What the agent sent goes first: masking can hide what is wrong with it, and is to
    # blame for a mismatch only when what was sent matches.
    wrong = problem(arguments)
    if wrong is not None:
        return f"{wrong.field}: {wrong.message}"
    try:
        masked = _redacted(arguments)
    except _KeyMasked:
        return _MASKED.format(what="would change a property name")
    wrong = problem(masked) if masked != arguments else None
    if wrong is not None:
        said = f"{wrong.field}: {wrong.message}"
        if isinstance(wrong, _BoundReached):
            return said
        return _MASKED.format(what=f"no longer matches the schema ({said})")
    try:
        text = output_text(masked)
    except ValueError:
        return "arguments: a number is too large to be written as JSON"
    try:
        reply_bytes = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return "arguments: a string holds half of a surrogate pair, which is not text"
    if reply_bytes > MAX_REPLY_BYTES:
        return f"arguments: the JSON result exceeds {MAX_REPLY_BYTES} UTF-8 bytes"
    # The record and a replay redact the reply text whole, where a name and its value
    # are read together: a result that would change there is not kept.
    if _redact(text) != text:
        return _MASKED.format(what="would change when it is read back")
    with turn.lock:
        if _now() >= deadline:
            return _OUT_OF_TIME
        if turn.stopped:
            return "the turn was stopped, so no result is kept. End your turn now"
        if call < turn.kept_call:
            return "a later call already handed a result in, and that one is kept"
        turn.result, turn.kept_call = masked, call
    return None


def output_text(result: dict[str, Any]) -> str:
    """The reply text of a turn whose result is *result*: the result as JSON."""
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


#: ``metadata.reason`` of the audit row of a result call approved with nobody asked.
APPROVAL_REASON: Final = "crew_api_result_tool"


def _is_result_call(slot: Any, event: Any) -> bool:
    """Whether *event* asks to run the result tool the gateway gave *slot*'s own turn.

    Only the identity the host read from the frame counts
    (``apps.agent_turn_limits.call_names``), and only while that session runs a
    result turn: the tool's name on any other server, or on any other session,
    matches nothing."""
    from kiro_crew.apps.agent_turn_limits import call_names
    from kiro_crew.session_directive import CORE_MCP_SERVER

    if turn_of(slot) is None or getattr(event, "child_low_fidelity", False) is not False:
        return False
    # The turn's own call: a sub-agent's call is left to the owner, and so is every
    # call of a backend that does not mark which calls are a sub-agent's.
    if getattr(event, "child_calls_marked", False) is not True:
        return False
    if getattr(event, "sub_session_id", None) or getattr(event, "native_child_call", False):
        return False
    names = call_names(event)
    return (
        names is not None
        and names[0] == CORE_MCP_SERVER
        and getattr(event, "tool_name", "") == RESULT_TOOL
    )


def _standing(grant: Any) -> Callable[[], bool] | None:
    """``None`` when *grant* (:attr:`ResultTurn.grant`) does not let its turn run now, else
    a check that answers from memory alone whether it still does. Blocking; raises when
    that cannot be read."""
    from kiro_crew.dashboard import crew_api_grant_turn, crew_api_owner_remote
    from kiro_crew.dashboard import local_authorization as la

    if isinstance(grant, crew_api_grant_turn.GrantTurn):
        return crew_api_grant_turn.standing(grant)
    return crew_api_owner_remote.turn_standing(grant, la.gateway_local_authorization())


async def _withdraw_if(slot: Any, result_turn: ResultTurn) -> Callable[[], bool] | None:
    """What takes back an approval of *result_turn*'s result call (:func:`_standing`, asked
    off the loop now), or ``None`` when nothing may approve it now. For a turn of a grant."""
    import asyncio

    try:
        stands = await asyncio.to_thread(_standing, result_turn.grant)
    except Exception:  # noqa: BLE001 - a grant that cannot be read approves nothing
        return None
    if stands is None or turn_of(slot) is not result_turn:
        return None

    def withdrawn() -> bool:
        try:
            return turn_of(slot) is not result_turn or not stands()
        except Exception:  # noqa: BLE001 - what cannot be judged goes to the owner
            return True

    return withdrawn


#: How often a grant's approval is sent: once more after a write to the grant or the App
#: took it back, when the grant, read again, still lets the turn run.
_APPROVAL_TRIES: Final = 2


async def approve_result_call(turn: Any, event: Any, person_needed: bool, waivers: Any) -> str:
    """Approve *event* when it is the call that hands *turn*'s result to the gateway.

    The tool runs nothing but :func:`submit` on the session's own turn, which only
    checks and keeps the arguments, so asking the owner about it would only stop an
    app's ``json_schema`` turn from ever answering (every other call of an app's
    turn waits for the owner, ``crew_api_app_turn``). It is the one tool this
    approves, on the one session its turn was given it; a call only a person may
    approve (*person_needed*, an operator confirm pattern, an ask rule) still asks.
    A grant that stops letting the turn run before the approval is written takes it back:
    it is read before the audit row, again after it, and once more from memory as the
    approval is written (``withdraw_if``, :func:`_standing`).
    ``"approved"`` or ``"refused"`` when this answered the request, ``""`` to leave
    it to the rungs after it.
    """
    if person_needed or not _is_result_call(turn.slot, event):
        return ""
    result_turn = turn_of(turn.slot)
    # The gate judged this call with no card behind it (``gate_fails_closed``), so a
    # governance check it could not run refused the call rather than passing it.
    if getattr(turn, "_gate_failed_closed", False) is not True:
        return ""
    import asyncio

    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    # Off the loop: after a degraded config load it reads the config files on every call.
    if await asyncio.to_thread(chat_runner._operator_confirms_call, turn.state, event):
        return ""
    if await person_ask.needs_person(event, soft_confirm=True):
        return ""
    checks = dict(waivers)
    granted = result_turn if result_turn is not None and result_turn.grant is not None else None
    if granted is not None:
        # A transport that cannot take an approval back leaves the call to the owner.
        if "withdraw_if" not in inspect.signature(turn.client.approve_tool).parameters:
            return ""
        # Asked here too, so a call nothing may approve writes no approval row.
        if await _withdraw_if(turn.slot, granted) is None:
            return ""
    if turn_of(turn.slot) is not result_turn:  # the request was answered meanwhile
        return ""
    from kiro_crew.sel import sel

    row = {
        "session_key": turn.session_key,
        "agent": turn.slot.agent or "kirocrew",
        "source": "crew_api",
        "tool_name": f"@kirocrew-core/{RESULT_TOOL}",
        "tool_kind": str(getattr(event, "tool_kind", "") or ""),
        "request_id": str(getattr(event, "request_id", "") or ""),
    }
    meta = {"reason": APPROVAL_REASON}
    # Audit-or-ask, as an unattended App's call: nobody sees this approval, so its
    # record is written and flushed first, off the loop.
    write = asyncio.create_task(
        asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                **row, outcome="auto_approved", metadata=meta, critical=True
            )
        )
    )
    try:
        await asyncio.shield(write)
    except asyncio.CancelledError:

        async def decline_after_write() -> None:
            try:
                await write
            except Exception:  # noqa: BLE001 - no approval row to follow
                return
            await _declined(row, meta)

        # The thread can finish after the stop. Keep the ordered cleanup running
        # even if another stop cancels this wait.
        await asyncio.shield(decline_after_write())
        raise
    except Exception:  # noqa: BLE001 - an approval that cannot be recorded asks the owner
        return ""
    if turn_of(turn.slot) is not result_turn:  # answered while the row was written
        await asyncio.shield(_declined(row, {**meta, "withdrawn": True}))
        return ""
    sent, answered = None, False
    try:
        for _ in range(_APPROVAL_TRIES if granted is not None else 1):
            if granted is not None:
                # After the row: writing it can take as long as the disk does.
                withdraw = await _withdraw_if(turn.slot, granted)
                if withdraw is None:
                    break
                checks["withdraw_if"] = withdraw
            try:
                sent = await turn.client.approve_tool(event.request_id, **checks)
                answered = True
                break
            except ApprovalWithdrawn:
                continue
    except BaseException:
        # A stop or an error between the row and the answer: the row must not stand
        # alone as the record of an approval that was never sent.
        await asyncio.shield(_declined(row, meta))
        raise
    if not answered:
        await asyncio.shield(_declined(row, {**meta, "withdrawn": True}))
        return ""
    if sent is not False:
        return "approved"
    await _declined(row, meta)
    return "refused"


async def _declined(row: dict[str, Any], meta: dict[str, Any]) -> None:
    """The audit row of a result-call approval that was not sent. Never raises."""
    import asyncio

    from kiro_crew.sel import sel

    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(**row, outcome="auto_approve_declined", metadata=meta)
        )
    except Exception:  # noqa: BLE001 - the refusal stands either way
        pass
