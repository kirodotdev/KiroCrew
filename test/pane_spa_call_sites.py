"""The dashboard SPA's own HTTP call sites, read from ``website/src``.

The pane relay's ALLOW set is derived from what the SPA calls, so the reader
has to see every spelling of a REAL request the SPA makes, and nothing else:

* a call: the ``get``/``post``/``put``/``patch``/``del``/``read`` helpers (bare or
  on ``apiTransport``/``api``, with or without a type argument), a plain
  ``fetch`` (the client module wraps it in ``jfetch``), ``apiTransport.request``
  and ``sendScoped`` (each a GET unless its init names a method), and the
  GET-only ``withResolve`` and ``EventSource``. The path is a literal, a module
  constant (``fetch(UPLOAD_PATH, ...)`` or ``${UPLOAD_PATH}`` in a template), and
  may carry a parenthesized optional query;
* a URL builder: a path literal in a position that hands a URL to the browser or
  to a caller that requests it, namely ``return``, a JSX ``src=``/``href=``, a
  ``.src``/``.href`` assignment, the replacement of a ``.replace``, a
  ``const <x>Url``/``<x>Src`` declaration, and the body of an arrow function
  bound to a ``const`` (``const srcOf = (p) => `/api/file-raw?...```). These are
  GETs.

A path literal anywhere else (a membership set, a prefix to compare against, a
comment) is NOT a request and is not counted, so it cannot widen the relay.

Each site becomes ``(METHOD, sample_path)``: the path expression's string
literals kept, each non-literal piece (a ``+ x +`` operand or a ``${...}``
interpolation) replaced by one sample segment, the query string dropped. The
caller resolves the sample against the live router to get the canonical route.
"""

from __future__ import annotations

import re
from pathlib import Path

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
}

#: Transports whose method is the init's ``method:``, GET when it names none.
_INIT_METHOD_CALLEES = frozenset({"fetch", "jfetch", "request", "sendScoped"})

_CALLEE = (
    r"(?<![\w.$])(?:apiTransport\.|api\.)?"
    r"(get|read|post|put|patch|del|fetch|jfetch|request|sendScoped|withResolve|EventSource)"
    # An optional type argument, `api.get<{ items: Row[] }>(`: no parentheses inside.
    r"(?:<[^()]*?>)?\(\s*"
)
_CALL_RE = re.compile(_CALLEE + r"(?=['\"`]/(?:api|v1)/)")
_METHOD_RE = re.compile(r"method:\s*['\"]([A-Z]+)['\"]")
_SPA_ROOT = Path(__file__).resolve().parents[1] / "website" / "src"


def _read_string(text: str, i: int) -> tuple[str, int]:
    """The string literal starting at ``text[i]`` (a quote) with each template
    interpolation replaced by the sample, and the index just past it."""
    quote = text[i]
    out: list[str] = []
    i += 1
    while i < len(text) and text[i] != quote:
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
_CONST_CALL_RE = re.compile(_CALLEE + r"([A-Z][A-Z0-9_]*)\b")
_LITERAL_RE = re.compile(r"(?<![\w$])['\"`](?=/(?:api|v1)/)")
_QUERY_START = ("?", "&", "#")
#: A helper whose name says it returns a query string (`memoryStoreQuery(store)`).
_QUERY_HELPER_RE = re.compile(r"\w*(?:Query|Params|Qs)\(")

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
            pieces.append(literal)
        else:
            i = _skip_operand(text, j)
            # A parenthesized optional query, `(slot ? '?slot=' + x : '')`, or a
            # query helper, `+ memoryStoreQuery(store)`, adds no path segment; any
            # other operand is one dynamic segment.
            operand = text[j:i]
            optional_query = operand.startswith("(") and _first_literal(operand).startswith(
                _QUERY_START
            )
            glued = not "".join(pieces).endswith("/")
            if not (glued or optional_query or _QUERY_HELPER_RE.match(operand)):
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


def _sources(root: Path) -> list[tuple[str, str]]:
    """``(relative path, text)`` of every non-test source. The built-in apps under
    ``apps/`` are skipped: they are moving out of core, their routes stay
    deny-other at the relay, and core's generated data must not name an app."""
    texts = []
    for path in sorted(root.rglob("*.ts*")):
        name = path.name
        parts = path.relative_to(root).parts
        if ".test." in name or name.endswith(".d.ts") or "test" in parts[:-1] or parts[0] == "apps":
            continue
        texts.append((path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")))
    return texts


#: A path builder: ``const cardPath = (id: string, verb: string) => `/api/cards/${encodeURIComponent(id)}/${verb}```.
_BUILDER_DEF_RE = re.compile(
    r"\bconst\s+(\w+)\s*=\s*\(([^()]*)\)\s*(?::\s*[\w<>\[\]| ]+)?=>\s*(`/(?:api|v1)/[^`]*`)"
)
_BUILDER_CALL_RE = re.compile(_CALLEE + r"(\w+)\(")


def _builders(texts: list[tuple[str, str]]) -> dict[str, tuple[list[str], str]]:
    """Each path builder's parameter names and its template literal."""
    out: dict[str, tuple[list[str], str]] = {}
    for _rel, text in texts:
        for m in _BUILDER_DEF_RE.finditer(text):
            params = [
                p.split(":", 1)[0].strip().rstrip("?") for p in m.group(2).split(",") if p.strip()
            ]
            out[m.group(1)] = (params, m.group(3))
    return out


def _builder_sample(text: str, i: int, builder: tuple[list[str], str]) -> str:
    """The sample path of ``builder(args...)`` whose argument list starts at
    ``text[i]``: a literal argument fills its parameter, any other is a sample."""
    params, template = builder
    args = []
    j = i
    while j < len(text) and text[j] != ")":
        end = _skip_operand(text, j)
        args.append(text[j:end].strip())
        j = end + 1 if end < len(text) and text[end] == "," else end
    for name, arg in zip(params, args):
        if arg[:1] in "'\"" and arg[-1:] == arg[:1]:
            value = arg[1:-1]
            template = re.sub(r"\$\{[^{}]*\b" + re.escape(name) + r"\b[^{}]*\}", value, template)
    return _read_string(template, 0)[0].split("?", 1)[0]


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
    constants = {m.group(1): m.group(3) for _rel, text in texts for m in _CONST_RE.finditer(text)}
    calls: dict[tuple[str, str], str] = {}
    builders = _builders(texts)

    def _add(key: tuple[str, str], rel: str, text: str, pos: int) -> None:
        calls.setdefault(key, f"{rel}:{text.count(chr(10), 0, pos) + 1}")

    for rel, raw in texts:
        text = _inline_constants(raw, constants)
        consumed: set[int] = set()
        for match in _CALL_RE.finditer(text):
            consumed.add(match.end())
            sample, init = _read_call(text, match.end())
            _add((_method_of(match.group(1), init), sample), rel, text, match.start())
        for match in _CONST_CALL_RE.finditer(text):
            value = constants.get(match.group(2))
            if value is not None:
                sample, init = _read_call(text, match.end(), first=value)
                _add((_method_of(match.group(1), init), sample), rel, text, match.start())
        for match in _BUILDER_CALL_RE.finditer(text):
            builder = builders.get(match.group(2))
            if builder is not None:
                sample = _builder_sample(text, match.end(), builder)
                method = _method_of(
                    match.group(1), text[match.end() : _skip_operand(text, match.end()) + 200]
                )
                _add((method, sample), rel, text, match.start())
        for match in _LITERAL_RE.finditer(text):
            pos = match.start()
            if pos in consumed or _in_comment(text, pos) or not is_url_builder(text, pos):
                continue
            sample, _ = _read_call(text, pos)
            _add(("GET", sample), rel, text, pos)
    return calls


def spa_call_sites(root: Path = _SPA_ROOT) -> set[tuple[str, str]]:
    """Every ``(METHOD, sample_path)`` the SPA's non-test sources request."""
    return set(spa_call_site_lines(root))
