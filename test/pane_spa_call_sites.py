"""The dashboard SPA's own HTTP call sites, read from ``website/src``.

The pane relay's ALLOW set is derived from what the SPA calls, so the reader
has to see every spelling of a REAL request the SPA makes, and nothing else:

* a call: the ``get``/``post``/``put``/``patch``/``del``/``read`` helpers (bare or
  on ``apiTransport``/``api``, with or without a type argument), a plain
  ``fetch`` (the client module wraps it in ``jfetch``), ``apiTransport.request``
  and ``sendScoped`` (each a GET unless its init names a method), and the
  GET-only ``withResolve`` and ``EventSource``. The path is a literal, a module
  constant (``fetch(UPLOAD_PATH, ...)`` or ``${UPLOAD_PATH}`` in a template), a
  path builder's result (see "Path builders" below), or a local holding a path,
  and may carry a parenthesized optional query;
* a URL builder: a path literal in a position that hands a URL to the browser or
  to a caller that requests it, namely ``return``, a JSX ``src=``/``href=``, a
  ``.src``/``.href`` assignment, the replacement of a ``.replace``, a
  ``const <x>Url``/``<x>Src`` declaration, and the body of an arrow function
  bound to a ``const`` (``const srcOf = (p) => `/api/file-raw?...```). These are
  GETs. A call through a builder is read with the call's own method.

A path literal anywhere else (a membership set, a prefix to compare against, a
comment) is NOT a request and is not counted, so it cannot widen the relay.

Each site becomes ``(METHOD, sample_path)``: the path expression's string
literals kept, each non-literal piece (a ``+ x +`` operand or a ``${...}``
interpolation) replaced by one sample segment, the query string dropped. The
caller resolves the sample against the live router to get the canonical route.
"""

from __future__ import annotations

import bisect
import functools
import posixpath
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import file_facts

#: One sample value for a dynamic path piece. Lowercase alphanumerics match any
#: ``{token}`` the router declares without a regex, and most that declare one.
_SAMPLE = "x1"

_HELPER_METHOD = {
    "get": "GET",
    "read": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "del": "DELETE",
    # URL builders for a DOM load (an <img>/<iframe>/download href) and a
    # server-sent event stream: always a GET.
    "withResolve": "GET",
    "EventSource": "GET",
    "enqueueAudio": "GET",
}

#: Transports whose method is the init's ``method:``, GET when it names none.
_INIT_METHOD_CALLEES = frozenset({"fetch", "jfetch", "request", "sendScoped"})

_CALLEE_RE = re.compile(
    r"(?<![\w.$])(?:(?:apiTransport|api|t)\.)?"
    r"(get|read|post|put|patch|del|fetch|jfetch|request|sendScoped|withResolve|EventSource|enqueueAudio)"
)
_METHOD_RE = re.compile(r"method:\s*['\"]([A-Z]+)['\"]")
_SPA_ROOT = Path(__file__).resolve().parents[1] / "website" / "src"


#: The characters each walk below acts on. It jumps from one to the next, because
#: stepping through the SPA's source a character at a time costs far more than
#: everything done at those characters.
_STRING_STOPS = {
    "'": re.compile(r"[\\']"),
    '"': re.compile(r'[\\"]'),
    "`": re.compile(r"[\\`$]"),
}
_MATCH_STOPS = re.compile(r"""[()\[\]{}'"`/]""")
_CONST_STOPS = re.compile(r"""[{}'"`/c]""")


def _read_string(text: str, i: int) -> tuple[str, int]:
    """The string literal starting at ``text[i]`` (a quote) with each template
    interpolation replaced by the sample, and the index just past it."""
    quote = text[i]
    out: list[str] = []
    i += 1
    stops = _STRING_STOPS[quote]
    while i < len(text):
        stop = stops.search(text, i)
        end = stop.start() if stop else len(text)
        if end > i:
            out.append(text[i:end])
            i = end
        if stop is None or text[i] == quote:
            break
        if text[i] == "\\":
            out.append(text[i + 1 : i + 2])
            i += 2
            continue
        if quote == "`" and text.startswith("${", i):
            start = i + 2
            depth, i = 1, i + 2
            while i < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[i], 0)
                i += 1
            # `${s ? `?session=${s}` : ''}` is an optional query, not a segment,
            # and so is a value glued onto a segment (`/api/guide/pending${q}`): a
            # dynamic segment always follows a `/`.
            glued = not out or not out[-1].endswith("/")
            if not glued and not _first_literal(text[start : i - 1]).startswith(_QUERY_START):
                out.append(_SAMPLE)
            continue
        out.append(text[i])
        i += 1
    return "".join(out), i + 1


def _skip_operand(text: str, i: int) -> int:
    """Index just past a non-literal operand: up to the next top-level ``+``,
    ``,`` or closing bracket."""
    depth = 0
    while i < len(text):
        ch = text[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return i
            depth -= 1
        elif ch in "'\"`":
            _, i = _read_string(text, i)
            continue
        elif depth == 0 and ch in "+,":
            return i
        i += 1
    return i


#: A module constant holding an API path (``const COMPOSER_UPLOAD_PATH =
#: '/api/upload/file'``), so a call passing the constant is read as that path.
_CONST_RE = re.compile(r"\bconst\s+([A-Z][A-Z0-9_]*)\s*=\s*(['\"`])(/(?:api|v1)/[^'\"`]*)\2")
_IMPORT_RE = re.compile(r"\bimport\s*\{([^}]*)\}\s*from\s*['\"](\.[^'\"]+)['\"]", re.S)
_LITERAL_RE = re.compile(r"(?<![\w$])['\"`](?=/(?:api|v1)/)")
_QUERY_START = ("?", "&", "#")
#: A helper whose name says it returns a query string (`memoryStoreQuery(store)`).
_QUERY_HELPER_RE = re.compile(r"\w*(?:Query|Params|Qs)\(")
#: An unresolved dynamic path tail cannot be sampled as its static prefix.
_DYNAMIC_PATH_TAIL_RE = re.compile(r"(?:\w+\.)*(?:path|route|url)", re.IGNORECASE)
_DYNAMIC_PATH_MARKER = "\x00path"

#: What may precede a path literal on its line for the literal to be a URL
#: builder (see the module docstring). Anchored at the end of the prefix.
_URL_BUILDER_PREFIXES = (
    re.compile(r"\breturn\s+$"),
    re.compile(r"\b(?:src|href|poster)=\{?\s*$"),
    re.compile(r"\.(?:src|href)\s*=\s*$"),
    re.compile(r"\.replace\(\s*(['\"`])[^'\"`]*\1\s*,\s*$"),
    re.compile(r"\b(?:const|let)\s+\w*(?:Url|URL|url|Src|src)\s*=\s*(?:\w+\s*\?\s*)?$"),
    re.compile(r"\bconst\s+\w+\s*=\s*\([^()]*\)\s*(?::\s*[\w<>\[\]| ]+)?=>\s*$"),
    # An object method named for the URL it returns (`exportUrl: (a, b) =>`).
    re.compile(r"\b\w*(?:Url|URL|Src)\s*:\s*\([^()]*\)\s*=>\s*$"),
)


def is_url_builder(text: str, pos: int) -> bool:
    """Whether the path literal at *pos* sits in a URL-builder position."""
    line_start = text.rfind("\n", 0, pos) + 1
    prefix = text[line_start:pos]
    if not prefix.strip():
        # The literal opens its own line: the builder is the line above it.
        prefix = text[text.rfind("\n", 0, max(0, line_start - 1)) + 1 : line_start].rstrip()
    return any(p.search(prefix) for p in _URL_BUILDER_PREFIXES)


def _first_literal(text: str) -> str:
    """The first string literal's text inside *text*, or ``""``."""
    for k, ch in enumerate(text):
        if ch in "'\"`":
            return _read_string(text, k)[0]
    return ""


def _read_call(text: str, i: int, first: str | None = None) -> tuple[str, str]:
    """The sample path of the call whose first argument starts at ``text[i]``,
    and the rest of the call's argument text (for a ``method:`` in its init).
    With *first* set (a constant's value), ``text[i]`` is just past the constant's
    name rather than at a literal."""
    pieces: list[str] = []
    query_may_have_started = False
    if first is None:
        literal, i = _read_string(text, i)
        pieces.append(literal)
    else:
        pieces.append(first)
    while True:
        j = i
        while j < len(text) and text[j].isspace():
            j += 1
        if j >= len(text) or text[j] != "+":
            break
        j += 1
        while j < len(text) and text[j].isspace():
            j += 1
        if j < len(text) and text[j] in "'\"`":
            literal, i = _read_string(text, j)
            # An ampersand after an opaque glued helper proves that helper opened
            # the query; it must not become part of the route path.
            if query_may_have_started and "?" not in "".join(pieces) and "&" in literal:
                literal = literal.split("&", 1)[0]
            pieces.append(literal)
            query_may_have_started = False
        else:
            i = _skip_operand(text, j)
            # A parenthesized optional query, `(slot ? '?slot=' + x : '')`, or a
            # query helper, `+ memoryStoreQuery(store)`, starts the query; any
            # other operand is one dynamic segment.
            operand = text[j:i]
            optional_query = operand.startswith("(") and _first_literal(operand).startswith(
                _QUERY_START
            )
            query_helper = bool(_QUERY_HELPER_RE.match(operand))
            glued = not "".join(pieces).endswith("/")
            if optional_query or query_helper:
                pieces.append("?")
            elif glued and _DYNAMIC_PATH_TAIL_RE.fullmatch(operand.strip()):
                pieces.append(_DYNAMIC_PATH_MARKER)
            elif glued:
                query_may_have_started = True
            else:
                pieces.append(_SAMPLE)
    rest_end = _skip_operand(text, i + 1) if i < len(text) and text[i] == "," else i
    path = "".join(pieces).split("?", 1)[0].split("#", 1)[0]
    return path, text[i:rest_end]


def _method_of(callee: str, init: str) -> str:
    method = _HELPER_METHOD.get(callee, "GET")
    if callee in _INIT_METHOD_CALLEES:
        named = _METHOD_RE.search(init)
        if named:
            method = named.group(1)
    return method


def _in_comment(text: str, pos: int) -> bool:
    """Whether *pos* sits on a comment line (``//`` before it, or a JSDoc ``*``)."""
    line = text[text.rfind("\n", 0, pos) + 1 : pos]
    return "//" in line or line.lstrip().startswith(("*", "/*"))


@file_facts.per_text
def _starts(text: str, pattern: re.Pattern[str]) -> list[int]:
    return [m.start() for m in pattern.finditer(text) if not _in_comment(text, m.start())]


def _matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Each match of *pattern* in *text* outside a comment."""
    for start in _starts(text, pattern):
        match = pattern.match(text, start)
        assert match is not None
        yield match


def _sources(root: Path) -> list[tuple[str, str]]:
    """``(relative path, text)`` of every non-test source. The built-in apps under
    ``apps/`` are skipped: they are moving out of core, their routes stay
    deny-other at the relay, and core's generated data must not name an app."""
    texts = []
    for path in sorted(root.rglob("*.ts*")):
        if ".test." in path.name or path.name.endswith(".d.ts"):
            continue
        rel = path.relative_to(root)
        if "test" in rel.parts[:-1] or rel.parts[0] == "apps":
            continue
        texts.append((rel.as_posix(), path.read_text(encoding="utf-8")))
    return texts


@file_facts.per_text
def _top_level_constants(text: str) -> dict[str, str]:
    """API path constants declared at module scope in *text*."""
    out: dict[str, str] = {}
    depth = 0
    i = 0
    while stop := _CONST_STOPS.search(text, i):
        i = stop.start()
        past = _past_comment(text, i) if text[i] == "/" else i
        if past != i:
            i = past
            continue
        if text[i] in "'\"`":
            _, i = _read_string(text, i)
            continue
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            match = _CONST_RE.match(text, i)
            if match is not None:
                out[match.group(1)] = match.group(3)
                i = match.end()
                continue
        i += 1
    return out


def _relative_module(rel: str, specifier: str, texts: dict[str, str]) -> str | None:
    base = posixpath.normpath(posixpath.join(posixpath.dirname(rel), specifier))
    candidates = (base, f"{base}.ts", f"{base}.tsx", f"{base}/index.ts", f"{base}/index.tsx")
    return next((candidate for candidate in candidates if candidate in texts), None)


def _constants_by_file(texts: dict[str, str]) -> dict[str, dict[str, str]]:
    """Each module's own path constants plus constants it imports by name."""
    own = {rel: _top_level_constants(text) for rel, text in texts.items()}
    resolved: dict[str, dict[str, str]] = {}
    resolving: set[str] = set()

    def constants(rel: str) -> dict[str, str]:
        if rel in resolved:
            return resolved[rel]
        if rel in resolving:
            return dict(own[rel])
        resolving.add(rel)
        found = dict(own[rel])
        for match in _IMPORT_RE.finditer(texts[rel]):
            target = _relative_module(rel, match.group(2), texts)
            if target is None:
                continue
            imported = constants(target)
            for item in match.group(1).split(","):
                names = re.fullmatch(
                    r"\s*(?:type\s+)?([A-Za-z_$][\w$]*)(?:\s+as\s+([A-Za-z_$][\w$]*))?\s*",
                    item,
                )
                if names is None:
                    continue
                source_name, local_name = names.group(1), names.group(2) or names.group(1)
                if local_name not in found and source_name in imported:
                    found[local_name] = imported[source_name]
        resolving.remove(rel)
        resolved[rel] = found
        return found

    return {rel: constants(rel) for rel in texts}


# --- Path builders -----------------------------------------------------------
#
# A path builder is any function the SPA writes to compute a request path: a
# function declaration (exported or not), an object method, or an arrow bound to
# a ``const`` or an object property, whose body is one expression or a block
# that ``return``s one, maybe through its own ``const`` locals. A call through
# one (``post(decideApprovalPath(target, 'dismiss'))``, ``get(`${slotPath(s)}/x`)``
# or ``const path = slotPath(s); post(path)``) is read by evaluating the
# builder's return expressions with the call's literal arguments bound, so the
# request keeps the CALL's method: a builder the reader cannot see would leave
# only its ``return`` literal, counted as a GET.
#
# The tests run under Python only, and the TypeScript compiler is in
# ``website/node_modules``, which the Python lanes do not install, so this is a
# small evaluator over the source text rather than a TypeScript AST.

#: Keeps a combinatorial path expression (nested ternaries) from blowing up.
_MAX_SAMPLES = 32
#: How deep builders may call builders (and locals name locals).
_MAX_DEPTH = 8

_IDENT = r"[A-Za-z_$][\w$]*"
_FUNCTION_DEF_RE = re.compile(r"\bfunction\s*\*?\s*(" + _IDENT + r")\s*(?:<[^()]*?>)?\s*(?=\()")
_METHOD_DEF_RE = re.compile(r"^[ \t]*(?:async\s+)?(" + _IDENT + r")\s*(?=\()", re.MULTILINE)
_ARROW_DEF_RE = re.compile(
    r"(?:\b(?:const|let)\s+("
    + _IDENT
    + r")\s*(?::\s*[^=]+?)?\s*=|(?<![\w$.])("
    + _IDENT
    + r")\s*:)\s*(?:async\s+)?(?=\(|"
    + _IDENT
    + r"\s*=>)"
)
_LOCAL_DEF_RE = re.compile(r"\b(?:const|let)\s+(" + _IDENT + r")\s*(?::\s*[^=]+?)?\s*=(?![=>])\s*")
_TYPE_ALIAS_RE = re.compile(r"^[ \t]*(?:export\s+)?type\s+(" + _IDENT + r")\s*=\s*", re.MULTILINE)
_PARAM_LIST_RE = re.compile(r"\(([^()]*)\)")
_RETURN_RE = re.compile(r"\breturn\b[ \t]*(?=[^\s;}])")
_KEYWORDS = frozenset(
    {"if", "for", "while", "switch", "catch", "function", "return", "with", "super", "constructor"}
)
#: Calls that pass their argument's path through unchanged.
_PASSTHROUGH_CALLS = frozenset({"encodeURIComponent", "encodeURI", "String"})


class _Builder:
    """One path builder: its parameters (name, default expression), the
    expressions it may return, the ``const`` locals of its body, and the file
    it is written in (where a name its body uses resolves first)."""

    def __init__(
        self,
        params: list[tuple[str, str | None, set[str] | None]],
        returns: list[str],
        locals_: dict[str, list[tuple[int, str]]],
        home: _SourceFile,
    ) -> None:
        self.params = params
        self.returns = returns
        self.locals = locals_
        self.home = home


@file_facts.per_text
def _definitions(text: str) -> dict[str, list[tuple[int, bool]]]:
    """``(position before its parameters, is an arrow)`` of each definition, by name."""
    defs: dict[str, list[tuple[int, bool]]] = {}
    for m in _FUNCTION_DEF_RE.finditer(text):
        defs.setdefault(m.group(1), []).append((m.end(), False))
    for m in _METHOD_DEF_RE.finditer(text):
        if m.group(1) not in _KEYWORDS:
            defs.setdefault(m.group(1), []).append((m.end(), False))
    for m in _ARROW_DEF_RE.finditer(text):
        defs.setdefault(m.group(1) or m.group(2), []).append((m.end(), True))
    return defs


@file_facts.per_text
def _definition_spans(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, name)`` of each definition's body."""
    spans: list[tuple[int, int, str]] = []
    for name, definitions in _definitions(text).items():
        for open_paren, _arrow in definitions:
            if text[open_paren] == "(":
                close = _matching(text, open_paren)
            else:
                parameter = re.match(_IDENT, text[open_paren:])
                if parameter is None:
                    continue
                close = open_paren + parameter.end() - 1
            body = _body_after_params(text, close)
            if body is None:
                continue
            start, block = body
            end = _matching(text, start) if block else _expr_end(text, start)
            spans.append((start, end, name))
    return spans


class _SourceFile:
    """One source's text, constants and function definitions found by name. A
    definition's body is parsed only when a request names it, which keeps the
    pass over thousands of functions cheap."""

    def __init__(self, text: str, constants: dict[str, str]) -> None:
        self.text = text
        self.constants = constants
        self._defs = _definitions(text)
        self._builders: dict[str, list[_Builder]] = {}
        self._locals: dict[str, list[tuple[int, str]]] | None = None
        self._aliases: dict[str, set[str]] | None = None
        self._parameter_values: list[tuple[int, int, str, set[str]]] | None = None
        self._definition_spans: list[tuple[int, int, str]] | None = None
        self._guarded_prefixes: dict[str, str | None] = {}

    def names(self) -> set[str]:
        return set(self._defs)

    def builders(self, name: str) -> list[_Builder]:
        if name not in self._builders:
            found = (_builder_at(self, pos, arrow) for pos, arrow in self._defs.get(name, ()))
            self._builders[name] = [b for b in found if b is not None and b.returns]
        return self._builders[name]

    def enclosing_definition_name(self, pos: int) -> str | None:
        """The function or arrow definition whose body contains *pos*."""
        if self._definition_spans is None:
            self._definition_spans = _definition_spans(self.text)
        enclosing = [span for span in self._definition_spans if span[0] <= pos <= span[1]]
        return min(enclosing, key=lambda span: span[1] - span[0])[2] if enclosing else None

    def guarded_path_prefix(self, parameter: str) -> str | None:
        """A literal prefix required by an anchored regex guard on *parameter*."""
        if parameter in self._guarded_prefixes:
            return self._guarded_prefixes[parameter]
        for match in re.finditer(r"\bconst\s+(\w+)\s*=\s*/\^((?:\\.|[^/\\\n])*)/", self.text):
            guard, pattern = match.groups()
            if not re.search(
                r"\b" + re.escape(guard) + r"\.test\(\s*" + parameter + r"\s*\)", self.text
            ):
                continue
            prefix: list[str] = []
            i = 0
            while i < len(pattern):
                if pattern[i] == "\\" and i + 1 < len(pattern):
                    prefix.append(pattern[i + 1])
                    i += 2
                    continue
                if pattern[i] in ".[({[*+?|$^":
                    break
                prefix.append(pattern[i])
                i += 1
            if prefix:
                value = "".join(prefix)
                self._guarded_prefixes[parameter] = value
                return value
        self._guarded_prefixes[parameter] = None
        return None

    @property
    def locals(self) -> dict[str, list[tuple[int, str]]]:
        if self._locals is None:
            self._locals = _locals(self.text)
        return self._locals

    @property
    def aliases(self) -> dict[str, set[str]]:
        if self._aliases is None:
            self._aliases = {}
            for match in _TYPE_ALIAS_RE.finditer(self.text):
                values = _literal_union(
                    self.text[match.end() : _expr_end(self.text, match.end())], {}
                )
                if values is not None:
                    self._aliases[match.group(1)] = values
        return self._aliases

    def parameter_values(self, name: str, pos: int | None) -> set[str] | None:
        if pos is None:
            return None
        if self._parameter_values is None:
            self._parameter_values = _typed_parameter_values(self)
        enclosing = [
            row for row in self._parameter_values if row[0] <= pos <= row[1] and row[2] == name
        ]
        return min(enclosing, key=lambda row: row[1] - row[0])[3] if enclosing else None


def _past_comment(text: str, j: int) -> int:
    """Index just past the ``//`` or ``/* */`` comment starting at ``text[j]``, or
    *j* when none starts there, so an apostrophe in a comment opens no string."""
    if text.startswith("//", j):
        end = text.find("\n", j)
        return len(text) if end < 0 else end
    if text.startswith("/*", j):
        end = text.find("*/", j + 2)
        return len(text) if end < 0 else end + 2
    return j


def _matching(text: str, i: int) -> int:
    """Index of the bracket closing the one at ``text[i]``, skipping strings and
    comments."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack = [pairs[text[i]]]
    j = i + 1
    while j < len(text) and stack:
        stop = _MATCH_STOPS.search(text, j)
        if stop is None:
            j = len(text)
            break
        j = stop.start()
        ch = text[j]
        if ch == "/" and _past_comment(text, j) != j:
            j = _past_comment(text, j)
            continue
        if ch in "'\"`":
            _, j = _read_string(text, j)
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif stack and ch == stack[-1]:
            stack.pop()
        j += 1
    return j - 1


def _call_open_paren(text: str, after_name: int) -> int | None:
    """The call's opening parenthesis after a name and optional type arguments.

    Type arguments may contain nested generics and object types, so their end is
    found structurally rather than with a regular expression.
    """
    j = after_name
    while j < len(text) and text[j].isspace():
        j += 1
    if j < len(text) and text[j] == "<":
        angle = 1
        j += 1
        while j < len(text) and angle:
            if text[j] in "'\"`":
                _, j = _read_string(text, j)
                continue
            if text[j] == "<":
                angle += 1
            elif text[j] == ">":
                angle -= 1
            j += 1
        if angle:
            return None
        while j < len(text) and text[j].isspace():
            j += 1
    return j if j < len(text) and text[j] == "(" else None


@functools.lru_cache(maxsize=4096)
def _split_top(text: str, sep: str) -> list[str]:
    """*text* split on each top-level *sep* (one character), strings skipped. A
    ``+`` of ``++`` or ``+=`` is not a separator."""
    parts: list[str] = []
    depth, start, j = 0, 0, 0
    stops = re.compile(r"""[()\[\]{}'"`""" + re.escape(sep) + "]")
    while stop := stops.search(text, j):
        j = stop.start()
        ch = text[j]
        if ch in "'\"`":
            _, j = _read_string(text, j)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif (
            depth == 0
            and ch == sep
            and text[j + 1 : j + 2] not in ("+", "=")
            and text[j - 1 : j] != "+"
        ):
            parts.append(text[start:j])
            start = j + 1
        j += 1
    parts.append(text[start:])
    return parts


@functools.lru_cache(maxsize=4096)
def _split_top_operator(text: str, operator: str) -> list[str]:
    """*text* split on a top-level multi-character *operator*."""
    parts: list[str] = []
    depth, start, j = 0, 0, 0
    while j < len(text):
        ch = text[j]
        if ch == "/" and _past_comment(text, j) != j:
            j = _past_comment(text, j)
            continue
        if ch in "'\"`":
            _, j = _read_string(text, j)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0 and text.startswith(operator, j):
            parts.append(text[start:j])
            start = j + len(operator)
            j = start
            continue
        j += 1
    parts.append(text[start:])
    return parts


@functools.lru_cache(maxsize=4096)
def _ternary(text: str) -> tuple[str, str] | None:
    """The two branches of a top-level ``cond ? a : b``, or ``None``."""
    depth, j, question = 0, 0, -1
    nested = 0
    while j < len(text):
        ch = text[j]
        if ch in "'\"`":
            _, j = _read_string(text, j)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif (
            depth == 0
            and ch == "?"
            and text[j + 1 : j + 2] not in (".", "?")
            and text[j - 1 : j] != "?"
        ):
            if question < 0:
                question = j
            else:
                nested += 1
        elif depth == 0 and ch == ":" and question >= 0:
            if nested:
                nested -= 1
            else:
                return text[question + 1 : j], text[j + 1 :]
        j += 1
    return None


def _expr_end(text: str, i: int) -> int:
    """Index just past the expression starting at ``text[i]``: up to a top-level
    ``,``, ``;`` or closing bracket, or a line break the expression does not
    continue across (no operator ends the line or opens the next one)."""
    depth, j = 0, i
    while j < len(text):
        ch = text[j]
        if ch == "/" and _past_comment(text, j) != j:
            j = _past_comment(text, j)
            continue
        if ch in "'\"`":
            _, j = _read_string(text, j)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return j
            depth -= 1
        elif depth == 0 and ch in ",;":
            return j
        elif depth == 0 and ch == "\n":
            before = text[max(i, j - 80) : j].rstrip()
            after = text[j : j + 80].lstrip()
            if not (
                before.endswith(("+", "?", ":", "=", "(", "|", "&", "=>")) or after[:1] in "+?:.|&"
            ):
                return j
        j += 1
    return j


def _literal_union(text: str, aliases: dict[str, set[str]]) -> set[str] | None:
    """Literal values of a string-literal union or same-file alias."""
    text = text.strip()
    if re.fullmatch(_IDENT, text):
        return aliases.get(text)
    parts = _split_top(text, "|")
    if not parts:
        return None
    values: set[str] = set()
    for part in parts:
        part = part.strip()
        if not part or part[0] not in "'\"" or _read_string(part, 0)[1] != len(part):
            return None
        values.add(_read_string(part, 0)[0])
    return values or None


def _params(
    text: str, aliases: dict[str, set[str]]
) -> list[tuple[str, str | None, set[str] | None]]:
    """Name, default and literal-union values of each parameter."""
    out: list[tuple[str, str | None, set[str] | None]] = []
    for raw in _split_top(text, ","):
        raw = raw.strip()
        if not raw:
            continue
        name = re.match(r"(?:\.\.\.)?(" + _IDENT + r")", raw)
        default_parts = _split_top(raw, "=")
        default = "=".join(default_parts[1:]).strip() or None if len(default_parts) > 1 else None
        declaration = default_parts[0].strip()
        parameter = name.group(1) if name and raw[:1] not in "{[" else ""
        after_name = declaration[name.end() :] if name else ""
        after_name = after_name.lstrip().removeprefix("?").lstrip()
        type_text = after_name[1:].strip() if after_name.startswith(":") else ""
        out.append((parameter, default, _literal_union(type_text, aliases)))
    return out


@file_facts.per_text
def _literal_call_values(text: str) -> dict[tuple[str, int], set[str]]:
    """Literal and template arguments passed to named calls in *text*."""
    values: dict[tuple[str, int], set[str]] = {}
    for call in re.finditer(r"(?<![\w$.])(" + _IDENT + r")", text):
        open_paren = _call_open_paren(text, call.end())
        if open_paren is None:
            continue
        close = _matching(text, open_paren)
        for index, raw in enumerate(_split_top(text[open_paren + 1 : close], ",")):
            argument = raw.strip()
            if argument and argument[0] in "'\"`" and _read_string(argument, 0)[1] == len(argument):
                values.setdefault((call.group(1), index), set()).add(_read_string(argument, 0)[0])
    return values


def _typed_parameter_values(home: _SourceFile) -> list[tuple[int, int, str, set[str]]]:
    """Known parameter values and the function body where each is in scope."""
    out: list[tuple[int, int, str, set[str]]] = []
    called = _literal_call_values(home.text)
    for match in _PARAM_LIST_RE.finditer(home.text):
        params = _params(match.group(1), home.aliases)
        body = _body_after_params(home.text, match.end() - 1)
        if body is None:
            continue
        start, block = body
        end = _matching(home.text, start) if block else _expr_end(home.text, start)
        prefix = home.text[max(0, match.start() - 160) : match.start()]
        owner_match = re.search(
            r"(?:\bfunction\s+|\b(?:const|let)\s+)(" + _IDENT + r")[^;{}\n]*$",
            prefix,
        )
        owner = owner_match.group(1) if owner_match else ""
        for index, (name, _default, typed_values) in enumerate(params):
            called_values = called.get((owner, index), set()) if owner else set()
            values = typed_values or called_values
            if name and values:
                out.append((start, end, name, values))
    return out


def _body_after_params(text: str, close: int) -> tuple[int, bool] | None:
    """Where the body starts after the parameter list closing at *close*, and
    whether it is a block; ``None`` when no body follows (a call, not a def)."""
    j = close + 1
    while j < len(text) and text[j].isspace():
        j += 1
    if text.startswith(":", j):
        # A return type: up to the body, with braces inside ``<...>`` allowed.
        angle, j = 0, j + 1
        while j < len(text):
            if text[j] == "<":
                angle += 1
            elif text[j] == ">" and text[j - 1] != "=":
                angle -= 1
            elif angle == 0 and (text[j] == "{" or text.startswith("=>", j) or text[j] in ";\n"):
                break
            j += 1
    if text.startswith("=>", j):
        j += 2
        while j < len(text) and text[j].isspace():
            j += 1
        return (j, text.startswith("{", j))
    if text.startswith("{", j):
        return (j, True)
    return None


def _builder_at(home: _SourceFile, open_paren: int, arrow: bool) -> _Builder | None:
    """The builder in *home* whose parameter list opens at *open_paren* (or, for
    an arrow with one bare parameter, starts there); ``None`` when no body
    follows, as for a call."""
    text = home.text
    if text[open_paren] == "(":
        close = _matching(text, open_paren)
        params = _params(text[open_paren + 1 : close], home.aliases)
    else:
        name = re.match(_IDENT, text[open_paren:])
        if name is None:
            return None
        params = [(name.group(0), None, None)]
        close = open_paren + name.end() - 1
    body = _body_after_params(text, close)
    if body is None or (
        arrow and not text[close + 1 : close + 200].lstrip().startswith(("=>", ":"))
    ):
        return None
    start, block = body
    if not block:
        return _Builder(params, [text[start : _expr_end(text, start)]], {}, home)
    inner = text[start + 1 : _matching(text, start)]
    returns = [inner[m.end() : _expr_end(inner, m.end())] for m in _RETURN_RE.finditer(inner)]
    return _Builder(params, returns, _locals(inner), home)


def _locals(text: str) -> dict[str, list[tuple[int, str]]]:
    """Each ``const``/``let`` in *text* bound to a value (not to an arrow), with
    the position and expression of every binding of that name."""
    out: dict[str, list[tuple[int, str]]] = {}
    for m in _LOCAL_DEF_RE.finditer(text):
        expr = text[m.end() : _expr_end(text, m.end())]
        if not re.match(r"(?:async\s+)?(?:\([^()]*\)|" + _IDENT + r")\s*(?::[^=]*)?=>", expr):
            out.setdefault(m.group(1), []).append((m.start(), expr))
    return out


class _Scope:
    """What a path expression's names mean: the bound parameters and locals of
    the builder being evaluated, then its file's locals and constants, then the
    file's own builders and any file's builders."""

    def __init__(
        self,
        home: _SourceFile,
        index: dict[str, list[_SourceFile]],
        locals_: dict[str, list[tuple[int, str]]],
        bound: dict[str, set[str] | None] | None = None,
        pos: int | None = None,
    ) -> None:
        self.home = home
        self.index = index
        self.locals = locals_
        self.bound = bound or {}
        #: Where the call being read sits in its file, so a name bound more than
        #: once in the file resolves to its nearest binding above the call.
        self.pos = pos

    def builders_named(self, name: str) -> list[_Builder]:
        own = self.home.builders(name)
        if own:
            return own
        return [b for f in self.index.get(name, ()) for b in f.builders(name)]


def _cap_samples(values: set[str]) -> set[str]:
    return set(sorted(values)[:_MAX_SAMPLES]) if len(values) > _MAX_SAMPLES else values


def _join(prefixes: set[str], piece: set[str] | None, operand: str) -> set[str]:
    """Each prefix followed by *piece*. A dynamic piece (``None``) after a ``/``
    is one sample segment; glued onto a segment it adds nothing, while a query
    helper adds a marker so later literals cannot become route path."""
    if piece is None:
        stripped = operand.strip()
        query = bool(_QUERY_HELPER_RE.match(stripped))
        path_tail = bool(_DYNAMIC_PATH_TAIL_RE.fullmatch(stripped))
        return {
            (
                p + "?"
                if query
                else (
                    p + _SAMPLE
                    if p.endswith("/")
                    else p + _DYNAMIC_PATH_MARKER if path_tail and "?" not in p else p
                )
            )
            for p in prefixes
        }
    return _cap_samples(
        {p + "?" if s.startswith(_QUERY_START) else p + s for p in prefixes for s in piece}
    )


def _eval_template(text: str, scope: _Scope, depth: int) -> set[str]:
    """The values of the template literal *text* (backticks included)."""
    out = {""}
    i = 1
    literal: list[str] = []
    while i < len(text) - 1:
        if text[i] == "\\":
            literal.append(text[i + 1 : i + 2])
            i += 2
            continue
        if text.startswith("${", i):
            close = _matching(text, i + 1)
            out = {p + "".join(literal) for p in out}
            literal = []
            inner = text[i + 2 : close]
            out = _join(out, _eval(inner, scope, depth + 1), inner)
            i = close + 1
            continue
        literal.append(text[i])
        i += 1
    return {p + "".join(literal) for p in out}


def _eval(expr: str, scope: _Scope, depth: int = 0) -> set[str] | None:
    """The string values *expr* may take, or ``None`` when it is not a value the
    reader can follow (a request's dynamic piece)."""
    expr = expr.strip()
    expr = re.sub(r"\s+as\s+[\w.<>\[\]| ]+$", "", expr)
    if not expr or depth > _MAX_DEPTH:
        return None
    while expr[0] == "(" and _matching(expr, 0) == len(expr) - 1:
        expr = expr[1:-1].strip()
        if not expr:
            return None
    branches = _ternary(expr)
    if branches is not None:
        values = [_eval(b, scope, depth + 1) for b in branches]
        if all(v is None for v in values):
            return None
        return {s for v in values if v is not None for s in v}
    fallbacks = _split_top_operator(expr, "??")
    if len(fallbacks) > 1:
        values = [_eval(part, scope, depth + 1) for part in fallbacks]
        known = {s for value in values if value is not None for s in value}
        if any(value is None for value in values) and not any(
            value.startswith(("/api/", "/v1/")) for value in known
        ):
            return None
        return known or None
    operands = _split_top(expr, "+")
    if len(operands) > 1:
        out: set[str] = {""}
        for operand in operands:
            out = _join(out, _eval(operand, scope, depth + 1), operand)
            if len(out) > _MAX_SAMPLES:
                out = set(sorted(out)[:_MAX_SAMPLES])
        return out
    if expr[0] in "'\"`" and _read_string(expr, 0)[1] == len(expr):
        return _eval_template(expr, scope, depth) if expr[0] == "`" else {_read_string(expr, 0)[0]}
    if re.fullmatch(_IDENT, expr):
        return _eval_name(expr, scope, depth)
    call = re.match(r"(?:(?:" + _IDENT + r")\s*\.\s*)*(" + _IDENT + r")", expr)
    if call is not None:
        open_paren = _call_open_paren(expr, call.end())
        if open_paren is not None and _matching(expr, open_paren) == len(expr) - 1:
            return _eval_call(call.group(1), expr[open_paren + 1 : -1], scope, depth)
    return None


def _eval_name(name: str, scope: _Scope, depth: int) -> set[str] | None:
    if name in scope.bound:
        return scope.bound[name]
    for locals_, pos in ((scope.locals, None), (scope.home.locals, scope.pos)):
        bindings = locals_.get(name)
        if not bindings:
            continue
        above = [b for b in bindings if pos is not None and b[0] < pos]
        exprs = [above[-1][1]] if above else [e for _p, e in bindings]
        # A local stands for a path only: any other value (a slug, a flag) is a
        # dynamic piece, so an unrelated binding of the same name cannot fill one.
        values = {x for e in exprs for x in _eval(e, scope, depth + 1) or ()}
        paths = {x for x in values if x.startswith(("/api/", "/v1/"))}
        return paths or None
    parameter_values = scope.home.parameter_values(name, scope.pos)
    if parameter_values is not None:
        return parameter_values
    if name in scope.home.constants:
        return {scope.home.constants[name]}
    return None


def _eval_call(name: str, args_text: str, scope: _Scope, depth: int) -> set[str] | None:
    args = [a for a in _split_top(args_text, ",") if a.strip()]
    if name in _PASSTHROUGH_CALLS:
        return _eval(args[0], scope, depth + 1) if args else None
    out: set[str] = set()
    for builder in scope.builders_named(name):
        bound: dict[str, set[str] | None] = {}
        for k, (param, default, literals) in enumerate(builder.params):
            if not param:
                continue
            if k < len(args):
                bound[param] = _eval(args[k], scope, depth + 1) or literals
            elif default is not None:
                bound[param] = _eval(default, scope, depth + 1)
            else:
                bound[param] = literals
            if bound[param] is None:
                prefix = builder.home.guarded_path_prefix(param)
                if prefix is not None:
                    bound[param] = {prefix + _SAMPLE}
        inner = _Scope(builder.home, scope.index, builder.locals, bound)
        for ret in builder.returns:
            out |= _eval(ret, inner, depth + 1) or set()
    return out or None


def _request_paths(values: set[str] | None) -> set[str]:
    """The API paths among an expression's values, with the query dropped. The
    dynamic-path marker disqualifies a value only in its path part."""
    paths = {v.split("?", 1)[0].split("#", 1)[0] for v in values or ()}
    return {p for p in paths if p.startswith(("/api/", "/v1/")) and _DYNAMIC_PATH_MARKER not in p}


#: Positions where the browser itself loads a URL: ``src=``, ``href=``,
#: ``poster=``, ``.src =`` or ``.href =``. Each expression there is a GET.
_BROWSER_LOAD_PREFIXES = _URL_BUILDER_PREFIXES[1:3]
_BROWSER_LOAD_RE = re.compile(
    r"(?P<attribute>\b(?:src|href|poster))\s*=\s*(?P<jsx>\{)?|\.(?:src|href)\s*=\s*"
)
#: A non-transport call taking a builder's result (``openTab(exportUrl(a))``).
_TRANSPORT_CALLEES = ("get", "read", "post", "put", "patch", "del", "fetch", "request")


def _browser_loads(text: str, pos: int) -> bool:
    """Whether the expression at *pos* sits where the browser loads a URL."""
    prefix = text[text.rfind("\n", 0, pos) + 1 : pos]
    return any(p.search(prefix) for p in _BROWSER_LOAD_PREFIXES)


_IMPORT_KEYWORD_RE = re.compile(r"\bimport\b")
_FROM_RE = re.compile(r"\bfrom\b")
_WORD_RE = re.compile(r"\w+")
_OUTER_CALL_RE = re.compile(r"(?<![\w$.])(" + _IDENT + r")")


@file_facts.per_text
def _import_clauses(text: str) -> list[tuple[int, int]]:
    """Each ``import ... from`` clause as the span between the end of ``import``
    and the start of the last ``from`` before the next ``;``. A name is imported
    when it appears as a whole word inside one of these spans."""
    froms = [m.start() for m in _FROM_RE.finditer(text)]
    clauses: list[tuple[int, int]] = []
    for keyword in _IMPORT_KEYWORD_RE.finditer(text):
        start = keyword.end()
        end = text.find(";", start)
        if end < 0:
            end = len(text)
        last = bisect.bisect_right(froms, end - len("from")) - 1
        if last >= 0 and froms[last] >= start:
            clauses.append((start, froms[last]))
    return clauses


@file_facts.per_text
def _call_argument_starts(text: str) -> list[int]:
    """Where the first argument of each non-transport call in *text* begins."""
    starts: list[int] = []
    for outer in _OUTER_CALL_RE.finditer(text):
        if outer.group(1) in _TRANSPORT_CALLEES:
            continue
        open_paren = _call_open_paren(text, outer.end())
        if open_paren is None:
            continue
        first = open_paren + 1
        while first < len(text) and text[first].isspace():
            first += 1
        starts.append(first)
    return starts


def _browser_loaded_builders(
    inlined: list[tuple[str, str]], names: set[str], defines: Callable[[str, str], bool]
) -> set[str]:
    """Those of *names* whose result the browser loads, or a non-transport call
    takes, in the builder's own file or in a file importing it by name.

    Each file's import clauses and call arguments are found once and shared by
    every name, so no per-name pattern scans a whole file to decide whether it
    imports that name."""
    out: set[str] = set()
    clauses = {rel: _import_clauses(text) for rel, text in inlined}
    argument_starts: dict[str, list[int]] = {}
    imported_words = {
        rel: {word for start, end in clauses[rel] for word in _WORD_RE.findall(text, start, end)}
        for rel, text in inlined
    }
    for name in sorted(names):
        named_calls = re.compile(r"(?<![\w$.])" + re.escape(name) + r"\b")
        imported = re.compile(r"\b" + re.escape(name) + r"\b")
        handed_call = re.compile(re.escape(name) + r"\b")
        plain_word = _WORD_RE.fullmatch(name) is not None
        for rel, text in inlined:
            if plain_word:
                imports_name = name in imported_words[rel]
            else:
                # A name with ``$`` is not one word run: search each clause. The
                # search runs one character past the clause so the closing word
                # boundary sees the real text, and the match must end inside it.
                imports_name = any(
                    (found := imported.search(text, start, end + 1)) is not None
                    and found.end() <= end
                    for start, end in clauses[rel]
                )
            if not (defines(rel, name) or imports_name):
                continue
            browser_call = any(
                _call_open_paren(text, match.end()) is not None
                and _browser_loads(text, match.start())
                and not _in_comment(text, match.start())
                for match in named_calls.finditer(text)
            )
            if rel not in argument_starts:
                argument_starts[rel] = _call_argument_starts(text)
            handed = any(
                (inner := handed_call.match(text, first)) is not None
                and _call_open_paren(text, inner.end()) is not None
                for first in argument_starts[rel]
            )
            if handed or browser_call:
                out.add(name)
                break
    return out


def _inline_constants(text: str, constants: dict[str, str]) -> str:
    """*text* with each ``${CONST}`` naming a known path constant replaced by its
    value, so ``api.get(`${OWN_PATH}?app=${a}`)`` reads as a literal call."""
    return re.sub(
        r"\$\{([A-Z][A-Z0-9_]*)\}",
        lambda m: constants.get(m.group(1), m.group(0)),
        text,
    )


def spa_call_site_lines(root: Path = _SPA_ROOT) -> dict[tuple[str, str], str]:
    """Every ``(METHOD, sample_path)`` the SPA's non-test sources request, each
    with the first ``file:line`` that requests it (the proof of the call)."""
    texts = _sources(root)
    raw_by_file = dict(texts)
    constants = _constants_by_file(raw_by_file)
    calls: dict[tuple[str, str], str] = {}
    inlined = [(rel, _inline_constants(raw, constants[rel])) for rel, raw in texts]
    files = {rel: _SourceFile(text, constants[rel]) for rel, text in inlined}
    index: dict[str, list[_SourceFile]] = {}
    for source in files.values():
        for name in source.names():
            index.setdefault(name, []).append(source)

    def _add(key: tuple[str, str], rel: str, text: str, pos: int) -> None:
        if key[1].startswith(("/api/", "/v1/")) and _DYNAMIC_PATH_MARKER not in key[1]:
            calls.setdefault(key, f"{rel}:{text.count(chr(10), 0, pos) + 1}")

    transport_path_builders: set[str] = set()
    expanded_transport_positions: set[tuple[str, int]] = set()

    # A local wrapper's transport arguments are evaluated once per wrapper call.
    # Binding one invocation at a time preserves the path/method pairing.
    for home_rel, home in files.items():
        home_text = home.text
        for transport in _matches(_CALLEE_RE, home_text):
            owner = home.enclosing_definition_name(transport.start())
            if owner is None:
                continue
            open_paren = _call_open_paren(home_text, transport.end())
            if open_paren is None:
                continue
            inner_start = open_paren + 1
            while inner_start < len(home_text) and home_text[inner_start].isspace():
                inner_start += 1
            inner_end = _expr_end(home_text, inner_start)
            inner_argument = home_text[inner_start:inner_end]
            builders = home.builders(owner)
            if not builders:
                continue
            builder = builders[0]
            parameter_names = [name for name, _default, _literals in builder.params if name]
            if not any(
                re.search(r"\b" + re.escape(name) + r"\b", inner_argument)
                for name in parameter_names
            ):
                continue
            rest_end = (
                _skip_operand(home_text, inner_end + 1)
                if home_text[inner_end : inner_end + 1] == ","
                else inner_end
            )
            init = home_text[inner_end:rest_end]
            shorthand = re.search(r"\bmethod\s*(?=,|})", init)
            if shorthand is None:
                continue
            expanded = False
            for caller_rel, caller_text in ((home_rel, home_text),):
                caller_scope = _Scope(files[caller_rel], index, {})
                for invocation in re.finditer(
                    r"(?<![\w$.])" + re.escape(owner) + r"\b", caller_text
                ):
                    call_open = _call_open_paren(caller_text, invocation.end())
                    if (
                        call_open is None
                        or caller_rel == home_rel
                        and any(
                            call_open == definition[0] for definition in home._defs.get(owner, ())
                        )
                    ):
                        continue
                    call_close = _matching(caller_text, call_open)
                    arguments = _split_top(caller_text[call_open + 1 : call_close], ",")
                    bound: dict[str, set[str] | None] = {}
                    caller_scope.pos = invocation.start()
                    for k, (parameter, default, literals) in enumerate(builder.params):
                        if not parameter:
                            continue
                        if k < len(arguments) and arguments[k].strip():
                            bound[parameter] = _eval(arguments[k], caller_scope) or literals
                        elif default is not None:
                            bound[parameter] = _eval(default, caller_scope) or literals
                        else:
                            bound[parameter] = literals
                    inner_scope = _Scope(home, index, builder.locals, bound, transport.start())
                    samples = _request_paths(_eval(inner_argument, inner_scope))
                    methods = {_method_of(transport.group(1), init)}
                    shorthand = re.search(r"\bmethod\s*(?=,|})", init)
                    if shorthand is not None:
                        methods = {
                            value.upper() for value in _eval_name("method", inner_scope, 0) or ()
                        } or methods
                    for method in methods:
                        for sample in samples:
                            _add((method, sample), caller_rel, caller_text, invocation.start())
                    expanded |= bool(samples)
            if expanded:
                expanded_transport_positions.add((home_rel, transport.start()))

    # The evaluator owns every transport argument, including direct literals.
    # One pass keeps builders, typed parameters and query helpers from being
    # shadowed by a less informed literal sample.
    for rel, text in inlined:
        scope = _Scope(files[rel], index, {})
        for match in _matches(_CALLEE_RE, text):
            if (rel, match.start()) in expanded_transport_positions:
                continue
            open_paren = _call_open_paren(text, match.end())
            if open_paren is None:
                continue
            start = open_paren + 1
            while start < len(text) and text[start].isspace():
                start += 1
            scope.pos = start
            end = _expr_end(text, start)
            argument = text[start:end]
            rest_end = _skip_operand(text, end + 1) if text[end : end + 1] == "," else end
            method = _method_of(match.group(1), text[end:rest_end])
            stripped = argument.strip()
            if (
                stripped
                and stripped[0] in "'\"`"
                and "${" not in stripped
                and _read_string(stripped, 0)[1] == len(stripped)
            ):
                samples = _request_paths({_read_string(stripped, 0)[0]})
            else:
                samples = _request_paths(_eval(argument, scope))
            if samples:
                for found in re.finditer(r"(?:\w+\.)*(" + _IDENT + r")", argument):
                    if (
                        found.group(1) not in _PASSTHROUGH_CALLS
                        and _call_open_paren(argument, found.end()) is not None
                    ):
                        transport_path_builders.add(found.group(1))
            for sample in samples:
                _add((method, sample), rel, text, match.start())

    # Browser URL attributes and properties consume expressions, not only
    # literals. Evaluate them in their source scope so a local may lead through
    # a path builder with its original arguments.
    browser_expression_paths: set[str] = set()
    for rel, text in inlined:
        scope = _Scope(files[rel], index, {})
        for match in _matches(_BROWSER_LOAD_RE, text):
            if match.group("attribute") is not None and text.rfind(
                "<", 0, match.start()
            ) <= text.rfind(">", 0, match.start()):
                continue
            start = match.end()
            open_brace = start - 1 if match.group("jsx") is not None else None
            while start < len(text) and text[start].isspace():
                start += 1
            if open_brace is not None:
                close = _matching(text, open_brace)
                expression = text[start:close]
            elif start < len(text) and text[start] in "'\"`":
                _value, close = _read_string(text, start)
                expression = text[start:close]
            else:
                close = _expr_end(text, start)
                expression = text[start:close]
            scope.pos = start
            samples = _request_paths(_eval(expression, scope))
            browser_expression_paths.update(samples)
            for sample in samples:
                _add(("GET", sample), rel, text, match.start())

    url_literals: list[tuple[str, str, int, str | None]] = []
    for rel, text in inlined:
        for match in _matches(_LITERAL_RE, text):
            pos = match.start()
            if not is_url_builder(text, pos):
                continue
            sample, _ = _read_call(text, pos)
            url_literals.append((rel, sample, pos, files[rel].enclosing_definition_name(pos)))
    producers = {p for _r, _s, _p, p in url_literals if p in transport_path_builders}
    browser_used = _browser_loaded_builders(
        inlined, producers, lambda rel, name: name in files[rel].names()
    )
    read_paths = {path for _method, path in calls}
    by_rel = dict(inlined)
    for rel, sample, pos, producer in url_literals:
        text = by_rel[rel]
        # A literal the browser loads (``src=``, ``.href =``) is a GET whatever
        # else the SPA does with that path. A literal that only defines a URL (a
        # ``return``, a ``const fooUrl``) is a GET only when no transport call
        # owns it: the call that consumes a builder or constant sets the method,
        # unless the browser also loads that builder's result.
        if producer is not None and any(
            path == sample or path.startswith(sample.rstrip("/") + "/")
            for path in browser_expression_paths
        ):
            continue
        if not _browser_loads(text, pos):
            if producer in transport_path_builders and producer not in browser_used:
                continue
            if producer not in browser_used and sample in read_paths:
                continue
        _add(("GET", sample), rel, text, pos)
    return calls


def spa_call_sites(root: Path = _SPA_ROOT) -> set[tuple[str, str]]:
    """Every ``(METHOD, sample_path)`` the SPA's non-test sources request."""
    return set(spa_call_site_lines(root))
