"""Validating untrusted tool arguments against a declared MCP ``inputSchema``.

:func:`validate_mcp_tool_arguments` enforces a fail-closed JSON Schema subset for
callers that are not the model (an MCP App iframe relaying ``tools/call``); a schema
``pattern`` is matched in a killable child process. It is not the ``jsonschema`` library
because it is stricter (a key nobody lists is refused), hands an ``integer`` slot ``3`` for
``3.0``, and bounds the time a schema from outside can take.

Callers import these names from :mod:`kiro_crew.validation`, which serves them; this
module never imports that facade.
"""

from __future__ import annotations

import functools
import json
import math
import operator
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Iterator
from typing import Any

from kiro_crew.validation_parts.field_engine import ValidationError

# ── MCP inputSchema validation (JSON Schema subset, fail-closed) ──

#: Hard caps so an adversarial payload/schema cannot DoS the validator.
_MCP_ARGS_MAX_DEPTH = 16
_MCP_ARGS_MAX_STRING = 1_000_000  # 1MB per string leaf

#: Bounds for evaluating a schema ``pattern`` against an untrusted value. The
#: PATTERN is server-controlled and the VALUE is app-controlled — a
#: pathological pair (e.g. ``(a+)+$`` + a long near-match) is a classic ReDoS.
_PATTERN_MAX_LEN = 512
_PATTERN_VALUE_MAX_LEN = 4096
_PATTERN_TIMEOUT_SECS = 2.0

#: Child source for the sandboxed match. CPython's ``re`` engine holds the GIL
#: for the entire match, so an in-process timeout (thread + join) cannot stop a
#: catastrophic backtrack — the abandoned worker would starve the whole
#: process. A subprocess is the only stdlib mechanism that both bounds the
#: wall clock AND kills the runaway CPU (``subprocess.run`` kills the child on
#: timeout). Exit codes: 0 = matched, 4 = no match. Any other is no verdict; 1 is
#: what Python itself exits with when the child fails.
_PATTERN_CHILD_SRC = (
    "import json,re,sys\n"
    "d=json.load(sys.stdin)\n"
    "sys.exit(0 if re.search(d['p'], d['v']) else 4)\n"
)


def _bounded_pattern_search(
    pattern: str,
    value: str,
    *,
    max_value_len: int = _PATTERN_VALUE_MAX_LEN,
    on_timeout: Callable[[], None] | None = None,
) -> bool | None:
    """``re.search`` with hard input-size caps and a killable wall-clock bound.

    Returns True/False for a completed match check, or ``None`` when the
    check could not be performed safely (oversized pattern/value, invalid
    pattern, or timeout) — callers treat ``None`` as fail-closed. A value
    longer than *max_value_len* is oversized; the default is the cap for an
    app-controlled tool argument, and a caller whose value is a whole message
    passes its own. *on_timeout* is called when the match ran out of time. The match
    runs in a short-lived subprocess that is KILLED on timeout, so a
    server-supplied ReDoS pattern cannot burn CPU beyond the bound (an
    in-process thread cannot be stopped and would hold the GIL for the whole
    catastrophic match). Pattern checks happen at app-interaction rate, so
    the interpreter-startup cost is acceptable.

    The child starts ``-I -S``: ``-I`` alone still imports ``site``, which runs
    every ``.pth`` line and ``sitecustomize`` in site-packages, and the child
    needs only ``json``, ``re`` and ``sys``. Of the gateway's environment it
    keeps only what an interpreter may need to start and to read its input as
    it does today: ``PATH`` and ``SYSTEMROOT`` (how Windows finds its
    libraries), the loader paths a build with a shared libpython is found
    through, and the locale names. A child that cannot start gives no verdict,
    which a hook matcher reads as no match, so those stay.
    ``dashboard.grep_lines`` keeps the same set.
    """
    if len(pattern) > _PATTERN_MAX_LEN or len(value) > max_value_len:
        return None
    # Imported here: a module-level name in this file is one the facade must declare.
    import os

    kept = (
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "SYSTEMROOT",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
    )
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, own interpreter
            [sys.executable, "-I", "-S", "-c", _PATTERN_CHILD_SRC],
            input=json.dumps({"p": pattern, "v": value}).encode("utf-8"),
            capture_output=True,
            timeout=_PATTERN_TIMEOUT_SECS,
            env={name: os.environ[name] for name in kept if name in os.environ},
        )
    except subprocess.TimeoutExpired:
        if on_timeout is not None:
            on_timeout()
        return None  # runaway match killed — fail closed
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 4:
        return False
    return None  # invalid pattern (or any other child failure) — fail closed


_JSON_SCHEMA_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "number": (int, float),
    "integer": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
    "null": type(None),
}


def _json_type_ok(value: Any, type_name: str) -> bool:
    expected = _JSON_SCHEMA_TYPES.get(type_name)
    if expected is None:
        # Unknown type name in the schema — fail closed rather than admit.
        return False
    if not isinstance(value, expected):
        return False
    # bool is a subclass of int: keep number/integer honest.
    if isinstance(value, bool) and type_name in ("number", "integer"):
        return False
    if type_name == "integer" and isinstance(value, float):
        # JSON Schema counts a number with a zero fractional part (3.0) as an
        # integer; ``is_integer`` is False for inf and nan.
        return value.is_integer()
    return True


def _integral_float_as_int(value: Any, schema: Any) -> Any:
    """Return ``int(value)`` for a float with no fraction in an ``integer``-only slot.

    JSON Schema counts ``3.0`` as an integer, so the type check admits it; the
    tool then gets the ``int`` its schema promised. A slot that also admits
    ``number`` keeps the float, matching ``workflows/schema.py``.
    """
    if not isinstance(value, float) or not isinstance(schema, dict):
        return value
    declared = schema.get("type")
    names = declared if isinstance(declared, list) else [declared]
    if "integer" in names and "number" not in names and value.is_integer():
        return int(value)
    return value


# Validation keywords the subset ENFORCES. A schema using any validation
# keyword outside this set and _APPLIED_SCHEMA_KEYWORDS (allOf, not,
# patternProperties, if/then, multipleOf, contains, …) is REJECTED fail-closed rather than partially
# enforced — ignoring a constraint the tool author wrote would forward values
# the tool declared forbidden.
_SUPPORTED_SCHEMA_KEYWORDS = frozenset(
    {
        "type",
        "required",
        "properties",
        "additionalProperties",
        "items",
        "enum",
        "const",
        "pattern",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)

# Annotation-only keywords (non-validating per JSON Schema draft 2020-12 —
# ``format`` is annotation-only unless the format-assertion vocabulary is
# explicitly enabled, which MCP does not require). Safe to ignore.
_ANNOTATION_SCHEMA_KEYWORDS = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "format",
        "$schema",
        "$id",
        "$comment",
        "deprecated",
        "readOnly",
        "writeOnly",
    }
)


#: What :func:`validate_mcp_tool_arguments` applies itself before the subset above. Kept out
#: of that set, which other callers use to refuse a schema before any value exists.
_APPLIED_SCHEMA_KEYWORDS = frozenset({"$defs", "definitions", "$ref", "anyOf", "oneOf"})
#: Most steps one call may take below a ``$ref`` or an alternative, where a small schema can name
#: itself many times over. A visit is one step, plus the work that grows with schema or value.
_MCP_ARGS_MAX_STEPS = 100_000
#: How many members, or characters that ``uniqueItems`` compares, take as long as one step.
_MCP_ARGS_STEP_SIZE = 32
#: What one pattern child costs: at most 500 of them below a ``$ref`` or an alternative.
_MCP_ARGS_PATTERN_STEPS = 200
#: And one that runs for all of ``_PATTERN_TIMEOUT_SECS``: the fourth one ends the call.
_MCP_ARGS_PATTERN_TIMEOUT_STEPS = 25_000
#: How many characters of a string are compared or copied as fast as one member is.
_MCP_ARGS_CHARS_PER_MEMBER = 1024
#: Most ``$ref`` and alternatives followed in a row for one value; past it is a loop.
_MCP_ARGS_MAX_HOPS = 16
#: Keywords that hold subschemas by name, so a key in there is no keyword.
_NAMED_SCHEMA_KEYWORDS = frozenset(
    {"properties", "$defs", "definitions", "patternProperties", "dependentSchemas"}
)
#: Keywords that hold values, not subschemas.
_SAMPLE_KEYWORDS = frozenset({"enum", "const", "default", "examples"})
#: The ``$schema`` values whose drafts give each keyword applied here the meaning it has here,
#: except that in Draft 7 a ``$ref`` hides every rule beside it. Draft 4 has no ``const``.
_READ_DRAFT = re.compile(
    r"https?://json-schema\.org/(draft-07|draft/2019-09|draft/2020-12)/schema#?"
)
# RFC 6901: what splits a ``$ref`` into keys. Not a file path, so the same on every OS.
_JSON_POINTER_SEPARATOR = "/"


class SchemaUnusable(ValidationError):
    """The tool's own schema cannot be checked, whatever the arguments are."""


class _Mismatch(ValidationError):
    """The schema itself forbids the value. The only error by which an alternative can lose."""


class _Walk:
    """What one call's check shares: the root schema, for ``$ref``, and its budgets."""

    def __init__(self, root: Any) -> None:
        self.root = root
        self.left = _MCP_ARGS_MAX_STEPS
        #: Below a ``$ref`` or an alternative, at any depth: the work is charged.
        self.metered = False
        #: What it takes to compare each container, about one per value in it, by its id.
        self.sizes: dict[int, int] = {}
        #: Inside an alternative, whose failure need not refuse the call.
        self.trying = False
        #: Inside a ``oneOf``, at any depth. An alternative that wrongly loses there forwards the
        #: call, so nothing that rests on Python's reading makes one lose: of a pattern, where
        #: the schema means ECMAScript's, or of a number too long for a double.
        self.counting = False
        #: The arguments hold a number past every double (``1e400``), which is read as infinity.
        self.endless = False
        #: Why the alternative being tried has no verdict so far: :meth:`doubt`.
        self.unsure: ValidationError | None = None
        #: The members to hand the tool as ``int``: their container, by its id and their key.
        self.ints: dict[tuple[int, Any], Any] = {}
        #: The number just checked is a ``3.0`` that an ``integer``-only slot took.
        self.whole = False
        #: What each ``$ref`` names, so a long one or a long list is read once.
        self.refs: dict[str, Any] = {}
        #: Each pattern's verdict on a string, so alternatives start no second child for it.
        self.matched: dict[tuple[str, str], bool | None] = {}
        #: The caller's own bounds on the pattern checks (:func:`validate_mcp_tool_arguments`).
        self.pattern_value_len = _PATTERN_VALUE_MAX_LEN
        self.before_pattern: Callable[[str, int], None] | None = None

    def size_of(self, value: Any) -> int:
        if isinstance(value, str):
            return 1 + len(value) // _MCP_ARGS_CHARS_PER_MEMBER
        return self.sizes.get(id(value), 1)

    def measure(self, value: Any, path: str, depth: int) -> int:
        """Refuse a value past the depth and string caps, whatever the schema says of it."""
        if depth > _MCP_ARGS_MAX_DEPTH:
            raise ValidationError(path, "exceeds max nesting depth")
        if isinstance(value, str) and len(value) > _MCP_ARGS_MAX_STRING:
            raise ValidationError(path, "string exceeds max length")
        size = 1
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ValidationError(path, "object keys must be strings")
                size += self.size_of(key) - 1 + self.measure(item, f"{path}.{key}", depth + 1)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                size += self.measure(item, f"{path}[{i}]", depth + 1)
        else:
            self.endless |= isinstance(value, float) and not math.isfinite(value)
            return self.size_of(value)
        self.sizes[id(value)] = size
        return size

    def spend(self, steps: int, path: str) -> None:
        if not self.metered:
            return
        self.left -= steps
        if self.left < 0:
            raise ValidationError(path, "takes too many steps to check")

    def spend_visit(self, value: Any, schema: Any, path: str) -> None:
        """Charge one visit of *value* by *schema*, before any of its work."""
        if not self.metered:
            return
        work = len(value) if isinstance(value, (dict, list)) else 0
        work += len(path) // _MCP_ARGS_CHARS_PER_MEMBER
        if isinstance(schema, dict):
            work += len(schema)
            work += sum(len(part) for part in schema.values() if isinstance(part, (dict, list)))
            enum = schema.get("enum")
            compared = (len(enum) if isinstance(enum, list) else 0) + ("const" in schema)
            if compared:
                work += compared * self.size_of(value)
        self.spend(1 + work // _MCP_ARGS_STEP_SIZE, path)

    def doubt(self, error: ValidationError) -> None:
        """Refuse for a reason that does not show the schema forbids the value.

        In an alternative the check goes on, since a rule the value does break makes it lose
        whatever came first. Without one, *error* refuses the call.
        """
        if not self.trying:
            raise error
        self.unsure = self.unsure or error

    def nodes(self) -> Iterator[dict]:
        """Every object in the root schema where a subschema can stand."""
        todo = [self.root]
        while todo:
            node = todo.pop()
            if isinstance(node, list):
                todo.extend(node)
            if not isinstance(node, dict):
                continue
            yield node
            for key, below in node.items():
                if key in _NAMED_SCHEMA_KEYWORDS and isinstance(below, dict):
                    todo.extend(below.values())
                elif not _holds_data(key):
                    todo.append(below)

    @functools.cached_property
    def rebased(self) -> bool:
        """Whether a subschema names its own ``$id``, which changes what a ``$ref`` in it means."""
        below = (node for node in self.nodes() if node is not self.root)
        return any(isinstance(node.get("$id"), str) for node in below)

    @functools.cached_property
    def drafts(self) -> set[str | None]:
        """The drafts the schema declares anywhere, ``None`` for one this check does not read."""
        named = [node["$schema"] for node in self.nodes() if "$schema" in node]
        read = (isinstance(uri, str) and _READ_DRAFT.fullmatch(uri) for uri in named)
        return {found[1] if found else None for found in read}


def _holds_data(keyword: str) -> bool:
    """Whether what *keyword* holds is data, so nothing in it is a subschema."""
    return keyword in _SAMPLE_KEYWORDS or keyword.startswith("x-")


def _is_index(key: str) -> bool:
    """Whether *key* is how RFC 6901 writes a position in a list: ``0``, ``12``, never ``01``."""
    return len(key) < 10 and key.isascii() and key.isdigit() and str(int(key)) == key


def _local_ref(ref: Any, walk: _Walk, path: str) -> Any:
    """The subschema *ref* names inside the root schema; anything but a ``#/...`` pointer is refused."""
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise SchemaUnusable(path, "schema uses a `$ref` outside itself; failing closed")
    if walk.rebased:
        raise SchemaUnusable(path, "schema uses a `$ref` with a nested `$id`; failing closed")
    if ref in walk.refs:
        return walk.refs[ref]
    node = walk.root
    named = False  # Whether *node* holds subschemas by name.
    for part in urllib.parse.unquote(ref[2:]).split(_JSON_POINTER_SEPARATOR):
        key = part.replace("~1", _JSON_POINTER_SEPARATOR).replace("~0", "~")
        if not named and _holds_data(key):
            raise SchemaUnusable(path, "schema uses a `$ref` that names data; failing closed")
        named = not named and key in _NAMED_SCHEMA_KEYWORDS
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and _is_index(key) and int(key) < len(node):
            node = node[int(key)]
        else:
            raise SchemaUnusable(path, "schema uses a `$ref` that names nothing; failing closed")
    if not isinstance(node, (dict, bool)):
        raise SchemaUnusable(path, "schema uses a `$ref` to no schema; failing closed")
    walk.refs[ref] = node
    return node


def _refuse_rule_beside_old_ref(schema: dict, walk: _Walk, path: str) -> None:
    """Refuse a rule beside a ``$ref`` when the draft the schema declares ignores it.

    This check applies such a rule, so ``oneOf`` could count one match where there are two.
    """
    if "draft-07" not in walk.drafts:
        return
    notes = _ANNOTATION_SCHEMA_KEYWORDS | {"$ref", "$defs", "definitions"}
    if any(key not in notes and not key.startswith("x-") for key in schema):
        raise SchemaUnusable(
            path, "schema has a rule beside a `$ref`, which its draft ignores; failing closed"
        )


def _rewrite_whole(holder: Any, key: Any, walk: _Walk) -> None:
    """Note the ``int`` the schema promised the tool, for the member just checked."""
    if walk.whole:
        walk.ints[id(holder), key] = holder
    walk.whole = False


def _check_composed(
    value: Any, schema: dict, path: str, depth: int, walk: _Walk, hops: int
) -> tuple[set[str], bool]:
    """Check *value* against ``$ref``, ``anyOf`` (one or more) and ``oneOf`` (exactly one).

    Returns what :func:`_check` does, for the schemas that accept *value* together.
    """
    if hops > _MCP_ARGS_MAX_HOPS:
        raise SchemaUnusable(path, "schema follows a `$ref` in a loop; failing closed")
    keys: set[str] = set()
    closed = False
    if "$ref" in schema:
        _refuse_rule_beside_old_ref(schema, walk, path)
        target = _local_ref(schema["$ref"], walk, path)
        metered, walk.metered = walk.metered, True
        try:
            keys, closed = _check(value, target, path, depth, walk, hops)
        finally:
            walk.metered = metered
    for keyword in ("anyOf", "oneOf"):
        if keyword not in schema:
            continue
        branches = schema[keyword]
        if not (
            isinstance(branches, list)
            and branches
            and all(isinstance(b, (dict, bool)) for b in branches)
        ):
            raise SchemaUnusable(path, f"malformed `{keyword}` keyword shape")
        if keyword == "oneOf" and walk.endless:
            raise ValidationError(path, "cannot be counted beside a number out of range")
        counting = walk.counting
        outer = walk.whole, walk.metered, walk.trying, walk.unsure, walk.ints
        accepted = []
        doubts: list[ValidationError] = []
        walk.metered = walk.trying = True
        walk.counting = counting or keyword == "oneOf"
        try:
            for branch in branches:
                walk.whole, walk.unsure, walk.ints = False, None, {}
                try:
                    found = _check(value, branch, path, depth, walk, hops)
                except _Mismatch:
                    continue
                if walk.unsure:
                    doubts.append(walk.unsure)
                else:
                    accepted.append((found, walk.whole, walk.ints))
        finally:
            whole, walk.metered, walk.trying, walk.unsure, walk.ints = outer
            walk.counting = counting
        walk.whole = whole
        if (keyword == "oneOf" and len(accepted) > 1) or not (accepted or doubts):
            says = f"matches {len(accepted) or 'none'} of the `{keyword}` schemas"
            if accepted and counting:
                walk.doubt(ValidationError(path, says))
                continue
            raise _Mismatch(path, says)
        if doubts and (keyword == "oneOf" or not accepted):
            walk.doubt(doubts[0])
            continue
        walk.whole = whole or all(took for _, took, _ in accepted)
        # Only what every schema that took the value calls an ``integer``.
        shared = set.intersection(*(set(ints) for _, _, ints in accepted))
        walk.ints.update((at, accepted[0][2][at]) for at in shared)
        keys = keys.union(*(names for (names, _), _, _ in accepted))
        closed = closed or all(shut for (_, shut), _, _ in accepted)
    return keys, closed


def _reject_unsupported_keywords(schema: dict, path: str) -> None:
    unsupported = [
        k
        for k in schema
        if k not in _SUPPORTED_SCHEMA_KEYWORDS and k not in _ANNOTATION_SCHEMA_KEYWORDS
    ]
    if unsupported:
        raise SchemaUnusable(
            path,
            "schema uses unsupported validation keyword(s) "
            f"{sorted(unsupported)}; failing closed",
        )


def _json_equal(a: Any, b: Any, rounded: bool = False) -> bool:
    """JSON-semantics equality for ``enum``/``const``/``uniqueItems``.

    Python conflates ``True == 1`` and ``False == 0``, so a schema
    ``{"enum": [1]}`` or ``{"const": 1}`` would wrongly admit boolean ``true``
    (and vice-versa), forwarding a value the declared contract forbids. JSON
    keeps booleans and numbers as distinct types, so a boolean may equal ONLY a
    boolean. Numeric ``1 == 1.0`` is preserved (JSON has one number type). Arrays
    and objects compare member by member under the same rule, so a nested
    ``{"const": {"on": true}}`` does not admit ``{"on": 1}``.

    With *rounded*, an ``int`` in *a* also equals the float in *b* it rounds to: the text
    of *b* may have named that very number.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y, rounded) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k], rounded) for k in a)
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return False
    if rounded and isinstance(a, int) and isinstance(b, float):
        try:
            return float(a) == b
        except OverflowError:
            return b == (math.inf if a > 0 else -math.inf)
    return a == b


def _reject_malformed_keyword_shapes(schema: dict[str, Any], _path: str) -> None:
    """Reject a keyword present with the WRONG value shape (e.g. ``"type": 7``).

    Fail-closed: a malformed constraint must never be silently skipped and
    treated as "no constraint". Only shape is checked here — semantics are
    enforced by the main validator.
    """

    def _bad(key: str) -> None:
        raise SchemaUnusable(_path, f"malformed `{key}` keyword shape")

    t = schema.get("type")
    if "type" in schema and not (
        isinstance(t, str) or (isinstance(t, list) and all(isinstance(x, str) for x in t))
    ):
        _bad("type")
    if "enum" in schema and not isinstance(schema["enum"], list):
        _bad("enum")
    if "required" in schema and not (
        isinstance(schema["required"], list) and all(isinstance(x, str) for x in schema["required"])
    ):
        _bad("required")
    if "properties" in schema and not isinstance(schema["properties"], dict):
        _bad("properties")
    if isinstance(schema.get("properties"), dict):
        # Every property VALUE must be a subschema (object) or a boolean
        # subschema. A malformed value (e.g. the string "false") would otherwise
        # recurse to the "no subschema → return" branch and admit the field
        # UNVALIDATED — a fail-open hole. Reject the schema instead.
        for _pk, _pv in schema["properties"].items():
            if not isinstance(_pv, (dict, bool)):
                _bad("properties")
    if "additionalProperties" in schema and not isinstance(
        schema["additionalProperties"], (dict, bool)
    ):
        # Same fail-open risk for a malformed additionalProperties subschema.
        _bad("additionalProperties")
    if "items" in schema and not isinstance(schema["items"], (dict, bool)):
        _bad("items")
    if "uniqueItems" in schema and not isinstance(schema["uniqueItems"], bool):
        _bad("uniqueItems")
    if "pattern" in schema and not isinstance(schema["pattern"], str):
        _bad("pattern")
    for k in ("minLength", "maxLength", "minItems", "maxItems"):
        if k in schema and (not isinstance(schema[k], int) or isinstance(schema[k], bool)):
            _bad(k)
    for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if k in schema and (not isinstance(schema[k], (int, float)) or isinstance(schema[k], bool)):
            _bad(k)


def validate_mcp_tool_arguments(
    arguments: Any,
    input_schema: Any,
    *,
    _path: str = "arguments",
    _depth: int = 0,
    pattern_value_len: int = _PATTERN_VALUE_MAX_LEN,
    before_pattern: Callable[[str, int], None] | None = None,
    matched: dict[tuple[str, str], bool | None] | None = None,
) -> None:
    """Validate untrusted tool ``arguments`` against a declared MCP
    ``inputSchema`` (a JSON Schema subset). Raises :class:`ValidationError`.

    This is the shared boundary check for tool inputs that arrive from
    UNTRUSTED callers (e.g. an embedded MCP App iframe relaying
    ``tools/call``) rather than from the model. Fail-closed semantics —
    deliberately stricter than vanilla JSON Schema:

    * A tool that declares no usable ``inputSchema`` accepts ONLY ``{}``.
    * When ``properties`` is declared, unknown keys are rejected unless the
      schema explicitly sets ``additionalProperties`` to ``true`` or a schema.
    * Unknown ``type`` names in the schema reject rather than admit.
    * A schema using a validation keyword this subset does not enforce
      (``allOf``, ``not``, ``multipleOf``, …) REJECTS the call outright with
      :class:`SchemaUnusable` — constraints are never silently dropped.
      Annotation-only keywords (``title``, ``description``, ``format``, any
      ``x-`` extension, …) are ignored.
    * ``$ref``, ``anyOf``, ``oneOf``, ``$defs``, ``definitions`` and ``x-`` need a schema
      that declares no draft, or only Draft 7, 2019-09 or 2020-12.
    * An alternative loses only when the schema itself forbids the value. One this
      check cannot decide (a pattern on too long a string, a key nobody lists, in a
      ``oneOf`` a pattern that does not match, or a number that only a double's rounding
      may tell from the schema's) refuses the value, unless it is in an ``anyOf`` that
      another one accepts. Any other reason (a cap, the budget, an unusable schema, a
      ``oneOf`` beside a number past every double) refuses the call.
    * ``$ref`` is followed inside the schema only (``#/...``); a remote one, a
      dangling one, one into data (``default``, ``x-``) and a loop reject the call.
    * A key counts as declared when the object's own schema, its ``$ref`` or an
      ``anyOf``/``oneOf`` schema that accepts the object lists it. Two schemas that
      reach a nested object by different ways do not share their keys.

    Enforced keywords: ``type`` (str or list), ``required``, ``properties``,
    ``additionalProperties``, ``items``, ``enum``, ``const``, ``pattern``,
    ``minimum``/``maximum`` (+ exclusive forms), ``minLength``/``maxLength``,
    ``minItems``/``maxItems``, ``uniqueItems``, ``$ref``, ``anyOf``, ``oneOf``.
    Transport-level caps bound depth and string size regardless of schema, in one
    pass before it is read.

    A float with no fraction (``3.0``) satisfies ``integer``, as in JSON
    Schema. In an ``integer``-only slot it is rewritten IN PLACE to ``int``
    inside ``arguments``, so the tool receives ``3``.

    *pattern_value_len* is the longest string a ``pattern`` is checked on.
    *before_pattern* is called before each child process a ``pattern`` starts, with the
    path and how many verdicts *matched* holds, and may raise :class:`ValidationError` to
    end the check: a caller with bounds of its own on number or time sets them there.
    *matched* keeps each pattern's verdict on a string. Calls given the same dict start one
    child process for each pair between them; without it a call keeps its own.
    """
    walk = _Walk(input_schema)
    walk.pattern_value_len = pattern_value_len
    walk.before_pattern = before_pattern
    if matched is not None:
        walk.matched = matched
    walk.measure(arguments, _path, _depth)
    _check(arguments, input_schema, _path, _depth, walk)
    for (_, key), holder in walk.ints.items():
        holder[key] = int(holder[key])


def _check(
    arguments: Any, input_schema: Any, _path: str, _depth: int, walk: _Walk, hops: int = 0
) -> tuple[set[str], bool]:
    """Check one value against one subschema, *hops* ``$ref`` or alternatives in.

    Returns the keys the schema lists for an object, and whether it is closed to others.
    With *hops* a key it does not list is left for the schema that led here to refuse.
    """
    walk.spend_visit(arguments, input_schema, _path)
    # JSON Schema boolean subschemas: `true` accepts anything, `false` accepts
    # nothing. Handle explicitly — otherwise a `false` subschema (e.g.
    # `properties.x: false`, or `items: false`) falls through the dict gate and
    # is silently treated as "no constraint", forwarding a forbidden value.
    if input_schema is True:
        return set(), False
    if input_schema is False:
        raise _Mismatch(_path, "value forbidden by `false` schema")

    if _depth == 0 and not hops:
        if not isinstance(arguments, dict):
            raise ValidationError(_path, "must be a JSON object")
        if not isinstance(input_schema, dict):
            # No declared contract → only the empty call is admissible.
            if arguments:
                raise ValidationError(
                    _path, "tool declares no inputSchema; only empty arguments allowed"
                )
            return set(), False

    schema = input_schema if isinstance(input_schema, dict) else None
    if schema is None:
        return set(), False  # nested position with no subschema — nothing more to check
    composed = schema
    schema = {
        k: v
        for k, v in schema.items()
        if k not in _APPLIED_SCHEMA_KEYWORDS and not k.startswith("x-")
    }
    _reject_unsupported_keywords(schema, _path)
    _reject_malformed_keyword_shapes(schema, _path)
    if len(schema) != len(composed) and None in walk.drafts:
        # Another draft may ignore a rule applied here, so ``oneOf`` could count one match
        # where there are two. Only a schema with a keyword left out above can meet that.
        raise SchemaUnusable(
            _path, "schema composes under a `$schema` this check does not read; failing closed"
        )
    listed, closed = _check_composed(arguments, composed, _path, _depth, walk, hops + 1)

    declared_type = schema.get("type")
    names = declared_type if isinstance(declared_type, list) else [declared_type]
    if "type" in schema and not any(_json_type_ok(arguments, name) for name in names):
        wanted = declared_type if isinstance(declared_type, str) else f"one of {declared_type}"
        # A list that names a type we know still takes a value of it.
        if not names or any(name not in _JSON_SCHEMA_TYPES for name in names):
            raise SchemaUnusable(_path, f"expected {wanted}, an unknown type")
        raise _Mismatch(_path, f"expected {wanted}, got {type(arguments).__name__}")

    for keyword, says in (("enum", "not in enum"), ("const", "does not equal const")):
        if keyword not in schema:
            continue
        wants = schema["enum"] if keyword == "enum" else [schema["const"]]
        if any(_json_equal(arguments, want) for want in wants):
            continue
        if not walk.counting or not any(_json_equal(arguments, w, rounded=True) for w in wants):
            raise _Mismatch(_path, says)
        walk.doubt(ValidationError(_path, says))

    if isinstance(arguments, str):
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if isinstance(min_len, int) and len(arguments) < min_len:
            raise _Mismatch(_path, f"shorter than minLength {min_len}")
        if isinstance(max_len, int) and len(arguments) > max_len:
            raise _Mismatch(_path, f"exceeds maxLength {max_len}")
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            if (pattern, arguments) not in walk.matched:
                if walk.before_pattern is not None:
                    walk.before_pattern(_path, len(walk.matched))
                walk.spend(_MCP_ARGS_PATTERN_STEPS, _path)
                walk.matched[pattern, arguments] = _bounded_pattern_search(
                    pattern,
                    arguments,
                    max_value_len=walk.pattern_value_len,
                    on_timeout=lambda: walk.spend(_MCP_ARGS_PATTERN_TIMEOUT_STEPS, _path),
                )
            verdict = walk.matched[pattern, arguments]
            if verdict is None:
                # Oversized input, invalid pattern, or wall-clock timeout
                # (possible ReDoS) — fail closed rather than forward a value
                # whose declared constraint could not be safely checked.
                walk.doubt(
                    ValidationError(_path, "pattern constraint could not be safely evaluated")
                )
            elif not verdict and walk.counting:
                walk.doubt(ValidationError(_path, "does not match pattern"))
            elif not verdict:
                raise _Mismatch(_path, "does not match pattern")

    if isinstance(_integral_float_as_int(arguments, schema), int) and isinstance(arguments, float):
        walk.whole = True

    if isinstance(arguments, (int, float)) and not isinstance(arguments, bool):
        for keyword, breaks, sign in (
            ("minimum", operator.lt, ">="),
            ("maximum", operator.gt, "<="),
            ("exclusiveMinimum", operator.le, ">"),
            ("exclusiveMaximum", operator.ge, "<"),
        ):
            limit = schema.get(keyword)
            if not isinstance(limit, (int, float)) or not breaks(arguments, limit):
                continue
            says = f"must be {sign} {limit}"
            at_limit = isinstance(limit, float) and _json_equal(arguments, limit, rounded=True)
            if not (walk.counting and at_limit):
                raise _Mismatch(_path, says)
            walk.doubt(ValidationError(_path, says))

    if isinstance(arguments, list):
        max_items = schema.get("maxItems")
        if isinstance(max_items, int) and len(arguments) > max_items:
            raise _Mismatch(_path, f"exceeds maxItems {max_items}")
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(arguments) < min_items:
            raise _Mismatch(_path, f"fewer than minItems {min_items}")
        items = schema.get("items")
        if isinstance(items, (dict, bool)):
            # dict subschema OR a boolean schema (`items: false` rejects every
            # element; `items: true` accepts). Recursion handles all three.
            for i, item in enumerate(arguments):
                _check(item, items, f"{_path}[{i}]", _depth + 1, walk)
                _rewrite_whole(arguments, i, walk)
        if schema.get("uniqueItems") is True:
            # Runs after the item pass, so ``[3, 3.0]`` under ``integer`` items
            # compares as the ``[3, 3]`` the tool would receive.
            # O(n) via canonical JSON keys instead of O(n^2) ``in`` scans (an
            # app-controlled array could otherwise saturate a validation
            # worker). ``json.dumps`` renders ``true``/``1`` distinctly, so this
            # ALSO preserves JSON boolean-vs-number semantics (``True != 1``).
            def _json_key(value: Any) -> Any:
                # The form two JSON-equal values share: an integral float as an int,
                # so ``1`` and ``1.0`` count as one value.
                if isinstance(value, float) and value.is_integer():
                    return int(value)
                if isinstance(value, list):
                    return [_json_key(item) for item in value]
                if isinstance(value, dict):
                    return {key: _json_key(item) for key, item in value.items()}
                return value

            seen_keys: set[str] = set()
            for item in arguments:
                try:
                    key = json.dumps(_json_key(item), sort_keys=True, separators=(",", ":"))
                except (TypeError, ValueError):
                    key = repr(item)
                walk.spend(len(key) // _MCP_ARGS_STEP_SIZE, _path)
                if key in seen_keys:
                    raise _Mismatch(_path, "items not unique")
                seen_keys.add(key)

    if isinstance(arguments, dict):
        properties = schema.get("properties")
        props = properties if isinstance(properties, dict) else {}
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in arguments:
                    raise _Mismatch(f"{_path}.{key}", "required")
        additional = schema.get("additionalProperties")
        allow_extra = additional is True or isinstance(additional, dict)
        if isinstance(properties, dict) or allow_extra:
            closed = True
            listed = listed.union(props, arguments if allow_extra else ())
        for key, value in list(arguments.items()):
            sub = props.get(key)
            if sub is not None:
                _check(value, sub, f"{_path}.{key}", _depth + 1, walk)
                _rewrite_whole(arguments, key, walk)
            elif additional is False:
                # Fail-closed: an explicit ``additionalProperties: false``
                # rejects every undeclared key even when the schema declares
                # NO ``properties`` map at all (i.e. it accepts only ``{}``).
                raise _Mismatch(f"{_path}.{key}", "unknown field")
            elif closed and not hops and key not in listed:
                # Schemas that enumerate properties reject unlisted keys
                # unless additionalProperties opts in or a schema composed
                # here lists the key. JSON Schema itself would take the key.
                walk.doubt(ValidationError(f"{_path}.{key}", "unknown field"))
            elif isinstance(additional, dict):
                _check(value, additional, f"{_path}.{key}", _depth + 1, walk)
                _rewrite_whole(arguments, key, walk)
        return listed, closed
    return set(), False
