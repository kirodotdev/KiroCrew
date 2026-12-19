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
import json
import re
import weakref
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew.dashboard.crew_api_response_records import MAX_REPLY_BYTES
from kiro_crew.dashboard.openai_compat import _redact
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL, descriptor
from kiro_crew.validation import (
    _JSON_SCHEMA_TYPES,
    _PATTERN_MAX_LEN,
    _PATTERN_VALUE_MAX_LEN,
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
    #: Whether a subschema holds a ``pattern``: each string checked against one costs a
    #: child process (:func:`submit`).
    patterned: bool = False


@dataclass
class ResultTurn:
    """One turn that wants its answer as data: the format, and the result so far."""

    format: ResultFormat
    #: The last arguments that matched the schema, or ``None``.
    result: dict[str, Any] | None = field(default=None)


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


class _UnsupportedInClass(ValueError):
    """A character class Python re cannot read as ECMAScript does: a ``\\S`` inside
    one, or a ``[]`` or ``[^]``. The message says which."""


def _as_ecmascript(pattern: str) -> str:
    """*pattern* with each anchor ``$`` written as ``\\Z``, each ``.`` as
    ``_ANY_BUT_LINE_END`` and each ``\\s`` and ``\\S`` as a class of ``_SPACES``.

    Python's ``$`` also matches before a final newline; ECMAScript's, without the
    multiline flag, only at the end. Python's ``.`` also matches CR, U+2028 and
    U+2029; ECMAScript's, without the dotAll flag, none of the line terminators. A
    ``$`` or ``.`` escaped by a backslash or inside a character class is a literal
    and stays. A ``\\s`` inside a class becomes the ``_SPACES`` members inline; a
    ``\\S`` there, and a ``]`` that opens a class (``[]`` or ``[^]``), raise
    :class:`_UnsupportedInClass`: ECMAScript reads ``[]`` as matching nothing and
    ``[^]`` as any character, Python as a literal ``]``."""
    out: list[str] = []
    in_class = False
    escaped = False
    #: How far into a character class, to find a ``]`` first or after a leading ``^``.
    class_at = 0
    negated = False
    for char in pattern:
        if escaped:
            escaped = False
            if char == "s":
                out.append(_SPACES if in_class else f"[{_SPACES}]")
            elif char == "S" and in_class:
                raise _UnsupportedInClass("pattern has \\S inside a character class")
            elif char == "S":
                out.append(f"[^{_SPACES}]")
            else:
                out.append("\\" + char)
            if in_class:
                class_at += 1
        elif char == "\\":
            escaped = True
        elif in_class:
            out.append(char)
            if class_at == 0:
                negated = char == "^"
            if char == "]" and (class_at == 0 or (class_at == 1 and negated)):
                raise _UnsupportedInClass("pattern has [] or [^]")
            if char == "]":
                in_class = False
            class_at += 1
        elif char == "[":
            out.append(char)
            in_class = True
            class_at = 0
            negated = False
        elif char == "$":
            out.append("\\Z")
        elif char == ".":
            out.append(_ANY_BUT_LINE_END)
        else:
            out.append(char)
    if escaped:
        out.append("\\")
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
            if isinstance(min_length, int) and min_length > _PATTERN_VALUE_MAX_LEN:
                raise ValidationError(
                    path,
                    f"pattern is checked only on strings of at most {_PATTERN_VALUE_MAX_LEN} "
                    f"characters, and minLength asks for more",
                )
            # shortcut: ASCII `\d` and `\w`, an ECMAScript `\s` set, an end-of-string
            # `$` and a `.` that matches no line terminator via Python re, not a full
            # ECMAScript engine; a `\S` inside a character class, `[]` and `[^]` are
            # refused. Use one when the API needs the full dialect.
            try:
                checked_pattern = _ASCII_FLAG + _as_ecmascript(pattern)
            except _UnsupportedInClass as unsupported:
                raise ValidationError(path, f"{unsupported}, which is not supported") from None
            if len(checked_pattern) > _PATTERN_MAX_LEN:
                raise ValidationError(
                    path,
                    f"pattern is longer than {_PATTERN_MAX_LEN - len(_ASCII_FLAG)} characters "
                    f"once rewritten for ECMAScript semantics (each $ counts as 2, "
                    f"each . as {len(_ANY_BUT_LINE_END)}, each \\s as {len(_SPACES) + 2}, "
                    f"each \\S as {len(_SPACES) + 3})",
                )
            try:
                re.compile(checked_pattern)
            # ValueError: a UNICODE flag in the pattern beside the ASCII flag added above.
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


def _has_pattern(schema: dict[str, Any]) -> bool:
    """Whether a subschema of *schema*, a checked schema, holds a ``pattern``."""
    stack: list[Any] = [schema]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("pattern"), str):
            return True
        properties = node.get("properties")
        if isinstance(properties, dict):
            stack.extend(properties.values())
        stack.extend(node.get(keyword) for keyword in _SUBSCHEMA_KEYWORDS)
    return False


#: The most strings one result may hold when its schema has a ``pattern``: each string
#: a pattern reaches is matched in a child process of its own.
#: shortcut: 200 bounds the subprocess pattern checks of one call, chosen without a
#: measured need; raise it with a measured cost.
MAX_PATTERNED_STRINGS: Final = 200


def _more_strings_than(value: Any, limit: int) -> bool:
    """Whether *value* holds more than *limit* strings as values. Iterative."""
    count = 0
    stack: list[Any] = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            count += 1
            if count > limit:
                return True
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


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
        patterned=_has_pattern(checked),
    )


def instruction(result_format: ResultFormat) -> str:
    """The line that ends the prompt of a turn that wants *result_format*."""
    return (
        f"The app that sent this turn wants its answer as data named {result_format.name}. "
        f"When you have the answer, call the tool {RESULT_TOOL} (on kirocrew-core) with it "
        "as the arguments. They must match the tool's input schema. Your text reply is "
        "not passed to the app."
    )


#: The prompt of the one more turn a turn that ended without a result is given.
NUDGE: Final = (
    f"You ended the turn without calling {RESULT_TOOL}. The app needs the answer as "
    f"data: call {RESULT_TOOL} (on kirocrew-core) now, with arguments that match its "
    "input schema, and then end the turn."
)


def attach(slot: Any, result_format: ResultFormat) -> ResultTurn:
    """Keep *result_format* on the turn's *slot*, before the turn starts."""
    turn = _TURNS[slot] = ResultTurn(result_format)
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


def with_result_tool(policy: dict[str, Any] | None, slot: Any) -> dict[str, Any] | None:
    """*policy*, a session tool policy answer, with the result tool of *slot*'s turn.

    Unchanged (``None`` included) for a session that runs no result turn."""
    turn = turn_of(slot) if slot is not None else None
    if turn is None:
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


def submit(turn: ResultTurn, arguments: Any) -> str | None:
    """Keep *arguments* as *turn*'s result; what is wrong with them, or ``None``.

    The result kept is the one that leaves the gateway: each string in it redacted
    as reply text is, and checked against the schema after that, so the answer
    always matches the schema. Blocking: a schema ``pattern`` is matched in a child
    process."""
    # A ``true`` subschema stops the check below from walking what is under it, so the
    # depth is bounded here first, without recursion.
    if _nests_deeper_than(arguments, _MAX_JSON_DEPTH):
        return f"arguments: nests deeper than {_MAX_JSON_DEPTH} levels"
    if turn.format.patterned and _more_strings_than(arguments, MAX_PATTERNED_STRINGS):
        return (
            f"arguments: the schema has a pattern, and a result for it may hold at most "
            f"{MAX_PATTERNED_STRINGS} strings"
        )
    # Each check runs on a copy: the validator turns an integral float in an
    # ``integer`` slot into an int in place, and ``int(1e23)`` is not the number the
    # agent sent. The result kept is the agent's own decoded value.
    try:
        validate_mcp_tool_arguments(copy.deepcopy(arguments), turn.format.validation_schema)
    except ValidationError as wrong:
        return f"{wrong.field}: {wrong.message}"
    try:
        masked = _redacted(arguments)
    except _KeyMasked:
        return _MASKED.format(what="would change a property name")
    # A result redaction left as it was is the one already checked.
    try:
        if masked != arguments:
            validate_mcp_tool_arguments(copy.deepcopy(masked), turn.format.validation_schema)
    except ValidationError as wrong:
        return _MASKED.format(what=f"no longer matches the schema ({wrong.field}: {wrong.message})")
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
    turn.result = masked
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


async def approve_result_call(turn: Any, event: Any, person_needed: bool, waivers: Any) -> str:
    """Approve *event* when it is the call that hands *turn*'s result to the gateway.

    The tool runs nothing but :func:`submit` on the session's own turn, which only
    checks and keeps the arguments, so asking the owner about it would only stop an
    app's ``json_schema`` turn from ever answering (every other call of an app's
    turn waits for the owner, ``crew_api_app_turn``). It is the one tool this
    approves, on the one session its turn was given it; a call only a person may
    approve (*person_needed*, an operator confirm pattern, an ask rule) still asks.
    ``"approved"`` or ``"refused"`` when this answered the request, ``""`` to leave
    it to the rungs after it.
    """
    if person_needed or not _is_result_call(turn.slot, event):
        return ""
    # The gate judged this call with no card behind it (``gate_fails_closed``), so a
    # governance check it could not run refused the call rather than passing it.
    if getattr(turn, "_gate_failed_closed", False) is not True:
        return ""
    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    if chat_runner._operator_confirms_call(turn.state, event):
        return ""
    if await person_ask.needs_person(event, soft_confirm=True):
        return ""
    import asyncio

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
    try:
        sent = await turn.client.approve_tool(event.request_id, **waivers)
    except BaseException:
        # A stop or an error between the row and the answer: the row must not stand
        # alone as the record of an approval that was never sent.
        await asyncio.shield(_declined(row, meta))
        raise
    if sent is not False:
        return "approved"
    await _declined(row, meta)
    return "refused"


async def _declined(row: dict[str, Any], meta: dict[str, str]) -> None:
    """The audit row of a result-call approval that was not sent. Never raises."""
    import asyncio

    from kiro_crew.sel import sel

    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(**row, outcome="auto_approve_declined", metadata=meta)
        )
    except Exception:  # noqa: BLE001 - the refusal stands either way
        pass
