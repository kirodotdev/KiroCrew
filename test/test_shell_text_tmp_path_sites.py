"""No test writes a raw temp path into an unquoted word of the shell text it runs.

A test that writes a stub script, hands text to ``sh -c``, or plants a git config value
that git runs through ``sh -c`` gives that text to a shell, which reads ``(`` as syntax
and splits a word at a space. A temp path written into it raw then breaks the test for a
contributor whose temp folder holds either: the stub dies with a syntax error, a planted
program never runs, or a redirect writes to the first half of the path. A test that only
asserts the plant never ran then passes without checking anything. So a temp path in an
unquoted word of such text goes through ``shlex.quote``, ``shlex.join`` or
``shell_quoted``, or sits inside ``"..."``, where ``(`` and a space are literal.

Shell text is an f-string that:

* starts with a ``#!`` line naming a POSIX shell;
* is the item after ``-c`` in a list or tuple that starts with a shell, or the first
  argument of ``run_command``, ``os.system``, ``os.popen`` or a ``shell=True`` call,
  directly or through a name the same function binds to it;
* is the value of a git config key whose value git runs through ``sh -c`` (see
  :data:`_GIT_SHELL_KEYS`), set with ``git config <key> <value>`` or ``-c <key>=<value>``,
  or written as a ``<key> = {value}`` line of a git config file.

A raw expression set as such a git config value is checked too. ``gpg.program`` is not
such a key: git runs it without a shell, so a quoted value there names a file that does
not exist. A ``'...'`` that opens the script of a second shell (``sh -c '...'``) holds
an unquoted word for that shell, and a quoted path inside any other ``'...'`` is wrong,
because its own quotes close the outer ones: both are flagged.

A temp path is an expression built from ``tmp_path``, ``tmpdir``, ``tmp_path_factory`` or
``tempfile``, or from a name, ``self`` attribute or parameter bound to one in the same
module: a parameter counts when a call in the module passes it a temp path, or when it
names a fixture of the module that returns one. A quoting call ends the trail. Only
modules that spell one of those names and one of the shell texts are read: no other can
hold a site.

The scan cannot see shell text a test loads from a file and edits with ``.replace()``,
text joined with ``+``, a command line handed to a product parser that never runs it, or
a temp path that reaches a function only through another module's fixture or helper.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Iterator
from pathlib import Path

import file_facts
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_shell_text_tmp_path_sites")

#: The tree scan searches every test module and parses each that can hold a site, about
#: 22 s of CPU alone, so it gets more than eight times that (testing-conventions.md).
_SCAN_TIMEOUT_SECS = 400

#: A module must spell one of these to hold a temp path. They are names, never values.
_TMP_NAMES = ("tmp_path", "tmpdir", "tempfile")
_TMP_ROOTS = frozenset({"tmp_path", "tmpdir", "tmp_path_factory", "tempfile"})
_SHELLS = frozenset({"sh", "bash", "dash"})
_SHEBANG = re.compile(r"#!\S*?(?:/|env\s+)(?:sh|bash|dash)\b")
_QUOTERS = frozenset({"quote", "shell_quoted", "_shell_quoted"})
_TEMPFILE_CALLS = frozenset(
    {"mkdtemp", "gettempdir", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile", "mktemp"}
)
#: Calls that return their path argument as a path or a string, and path methods that
#: return a path: a temp path flows through them. Any other call ends the trail.
_PATH_CALLS = frozenset(
    {"str", "Path", "PurePath", "PosixPath", "fspath", "abspath", "realpath", "normpath"}
)
_PATH_METHODS = frozenset(
    {"joinpath", "as_posix", "resolve", "absolute", "with_name", "with_suffix", "expanduser"}
)
_SHELL_CALLS = frozenset({"run_command", "system", "popen"})
#: The last part of each git config key whose value git runs as a shell command line.
_GIT_SHELL_KEYS = frozenset(
    {
        "clean",
        "command",
        "driver",
        "external",
        "fsmonitor",
        "helper",
        "pager",
        "receivepack",
        "smudge",
        "sshcommand",
        "textconv",
        "uploadpack",
    }
)
_CONFIG_LINE = re.compile(r"(?:^|\n)[ \t]*([A-Za-z]+)[ \t]*=[ \t]*$")

_KEY = f"(?i:{'|'.join(sorted(_GIT_SHELL_KEYS))})"
#: How a module's source spells each shell text above. The lookbehinds stand in for a
#: ``\b`` in front: a pattern that starts with a literal is searched ten times as fast.
_SHELL_TEXTS = (
    re.compile("#!"),
    re.compile(r"""['"/](?:sh|bash|dash)['"][\s\S]*?['"]-[^'"\n]*c['"]"""),
    # A call with an argument: ``system(line)``, ``(os.system)(line)``.
    *(
        re.compile(rf"{source_corpus.called(call).pattern}(?!{source_corpus.TOKEN_GAP}\))")
        for call in sorted(_SHELL_CALLS)
    ),
    re.compile(
        rf"shell(?<!\wshell){source_corpus.TOKEN_GAP}=(?:[\s\\(]|#.*\n)*True\b",
    ),
    # ``"config", "<key>"``, then ``"-c", f"<key>=``, then a line ``<key> = {`` of a file.
    re.compile(rf"""config(?<=['"]config)['"][\s\S]*?[.'"}}]{_KEY}['"]"""),
    re.compile(rf"""-c['"][\s\S]*?[.'"]{_KEY}="""),
    re.compile(
        rf"""[\\'"\n][nt]?[ \t]*(?=[A-Za-z]+[ \t]*=[ \t]*(?:\{{|['"]+\s*[rRfF]+['"])){_KEY}"""
    ),
)

_Function = ast.FunctionDef | ast.AsyncFunctionDef
#: The nodes through which a temp path flows into a name, an attribute or a parameter.
_FLOWS = (
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
    ast.NamedExpr,
    ast.For,
    ast.AsyncFor,
    ast.comprehension,
    ast.withitem,
    ast.Return,
    ast.Yield,
    ast.Call,
)


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _const(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_quoting(node: ast.AST) -> bool:
    """True for a ``shlex.quote``, ``shlex.join``, ``quote`` or ``shell_quoted`` call."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _QUOTERS
    return isinstance(func, ast.Attribute) and (
        func.attr in _QUOTERS
        or (func.attr == "join" and isinstance(func.value, ast.Name) and "shlex" in func.value.id)
    )


def _quoted(node: ast.AST) -> bool:
    return any(_is_quoting(inner) for inner in ast.walk(node))


def _is_fixture(fn: _Function) -> bool:
    return any("fixture" in ast.unparse(d) for d in fn.decorator_list)


def _params(fn: _Function) -> list[str]:
    args = fn.args
    return [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]


def _own_nodes(fn: ast.AST) -> Iterator[ast.AST]:
    """Every node of *fn*'s body that no nested function or class owns."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def _target_names(target: ast.AST) -> Iterator[ast.AST]:
    if isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _target_names(element)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)
    else:
        yield target


class _Taint:
    """Which names, ``self`` attributes and parameters of one module hold a temp path."""

    def __init__(self, tree: ast.Module) -> None:
        self.cls: dict[int, str] = {}
        self.outer: dict[int, int] = {}
        self.functions: list[_Function] = []
        self._by_name: dict[str, _Function] = {}
        self._methods: dict[tuple[str, str], _Function] = {}
        self._walk(tree, "", 0)
        self.names: dict[int, set[str]] = {0: set()}
        self.attrs: dict[str, set[str]] = {}
        self.fixtures: set[str] = set()
        self.returners: set[str] = set()
        self._params: dict[int, set[str]] = {id(fn): set() for fn in self.functions}
        self._scopes = [(0, tree, "", [n for n in _own_nodes(tree) if isinstance(n, _FLOWS)])]
        self._scopes += [
            (id(fn), fn, self.cls[id(fn)], [n for n in _own_nodes(fn) if isinstance(n, _FLOWS)])
            for fn in self.functions
        ]
        for _ in range(8):
            if not self._sweep():
                break

    def _walk(self, node: ast.AST, cls: str, outer: int) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                self._walk(child, child.name, outer)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.append(child)
                self.cls[id(child)] = cls
                self.outer[id(child)] = outer
                if cls:
                    self._methods[(cls, child.name)] = child
                else:
                    self._by_name.setdefault(child.name, child)
                self._walk(child, cls, id(child))
            else:
                self._walk(child, cls, outer)

    def env(self, scope: int) -> tuple[set[str], ...]:
        """The live name sets *scope* reads: its own, each enclosing function's, the module's."""
        sets = []
        while scope:
            sets.append(self.names.setdefault(scope, set()))
            scope = self.outer[scope]
        return (*sets, self.names[0])

    def holds(self, node: ast.AST, names: tuple[set[str], ...], cls: str) -> bool:
        """True when *node* carries a temp path that no quoting call wraps."""
        if isinstance(node, ast.Name):
            return node.id in _TMP_ROOTS or any(node.id in held for held in names)
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                return node.attr in self.attrs.get(cls, ())
            return self.holds(node.value, names, cls)
        if isinstance(node, ast.Call):
            return self._returns_path(node, names, cls)
        if isinstance(node, ast.JoinedStr):
            return any(
                _unsafe(state, _quoted(field.value)) and self.holds(field.value, names, cls)
                for field, state in _placeholders(node)
            )
        if isinstance(node, ast.IfExp):
            parts: list[ast.AST] = [node.body, node.orelse]
        elif isinstance(node, (ast.BinOp, ast.BoolOp, ast.Subscript, ast.Starred)):
            parts = list(ast.iter_child_nodes(node))
        elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            parts = list(node.elts)
        elif isinstance(node, ast.Dict):
            parts = [v for v in (*node.keys, *node.values) if v is not None]
        else:
            return False
        return any(self.holds(part, names, cls) for part in parts)

    def _returns_path(self, call: ast.Call, names: tuple[set[str], ...], cls: str) -> bool:
        """True when *call* returns a path built from a temp path, by the name it calls."""
        name = _call_name(call)
        if name in _TEMPFILE_CALLS or name in self.returners:
            return True
        func = call.func
        if name in _PATH_METHODS and isinstance(func, ast.Attribute):
            return self.holds(func.value, names, cls)
        if name in _PATH_CALLS:
            return any(self.holds(arg, names, cls) for arg in call.args)
        return False

    def _callee(self, call: ast.Call, cls: str) -> tuple[_Function | None, int]:
        func = call.func
        if isinstance(func, ast.Name):
            init = self._methods.get((func.id, "__init__"))
            if init is not None:
                return init, 1
            return self._by_name.get(func.id), 0
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id in ("self", "cls"):
                return self._methods.get((cls, func.attr)), 1
        return None, 0

    def _sweep(self) -> bool:
        changed = False
        for scope, owner, cls, flows in self._scopes:
            own = self.names.setdefault(scope, set())
            names = self.env(scope)
            if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = set(_params(owner))
                seeded = self._params[scope] | (params & (self.fixtures | _TMP_ROOTS))
                if not seeded <= own:
                    own |= seeded
                    changed = True
            for node in flows:
                changed |= self._step(node, names, scope, cls, owner)
        return changed

    def _bind(self, targets: list[ast.AST], scope: int, cls: str) -> bool:
        changed = False
        for target in targets:
            for leaf in _target_names(target):
                if isinstance(leaf, ast.Name) and leaf.id not in self.names[scope]:
                    self.names[scope].add(leaf.id)
                    changed = True
                elif (
                    isinstance(leaf, ast.Attribute)
                    and isinstance(leaf.value, ast.Name)
                    and leaf.value.id in ("self", "cls")
                    and leaf.attr not in self.attrs.setdefault(cls, set())
                ):
                    self.attrs[cls].add(leaf.attr)
                    changed = True
        return changed

    def _step(
        self, node: ast.AST, names: tuple[set[str], ...], scope: int, cls: str, owner: ast.AST
    ) -> bool:
        if isinstance(node, ast.Assign) and self.holds(node.value, names, cls):
            return self._bind(list(node.targets), scope, cls)
        if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            if node.value is not None and self.holds(node.value, names, cls):
                return self._bind([node.target], scope, cls)
        if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            if self.holds(node.iter, names, cls):
                return self._bind([node.target], scope, cls)
        if isinstance(node, ast.withitem) and node.optional_vars is not None:
            if self.holds(node.context_expr, names, cls):
                return self._bind([node.optional_vars], scope, cls)
        returned = isinstance(node, (ast.Return, ast.Yield)) and node.value is not None
        if returned and isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert isinstance(node, (ast.Return, ast.Yield)) and node.value is not None
            if owner.name not in self.returners and self.holds(node.value, names, cls):
                self.returners.add(owner.name)
                if _is_fixture(owner):
                    self.fixtures.add(owner.name)
                return True
        if isinstance(node, ast.Call):
            return self._pass_to_callee(node, names, cls)
        return False

    def _pass_to_callee(self, call: ast.Call, names: tuple[set[str], ...], cls: str) -> bool:
        callee, offset = self._callee(call, cls)
        if callee is None:
            return False
        params = _params(callee)
        held = self._params[id(callee)]
        before = len(held)
        for index, arg in enumerate(call.args):
            slot = index + offset
            if slot < len(callee.args.posonlyargs) + len(callee.args.args):
                if self.holds(arg, names, cls):
                    held.add(params[slot])
        for keyword in call.keywords:
            if keyword.arg in params and self.holds(keyword.value, names, cls):
                held.add(keyword.arg)
        return len(held) != before


def _placeholders(text: ast.JoinedStr) -> Iterator[tuple[ast.FormattedValue, str]]:
    """Each placeholder of *text* with the shell quoting around it.

    The quoting is ``""`` (none), ``"'"``, ``'"'``, ``"-c"`` (a ``'...'`` right after
    ``-c``, the script of a second shell, unquoted for that shell) or ``'-c"'`` (inside
    ``"..."`` in such a script). A ``$(...)`` starts unquoted, wherever it sits.
    """
    state = ""
    nested: list[str] = []
    for part in text.values:
        literal = _const(part)
        if literal is None:
            assert isinstance(part, ast.FormattedValue)
            yield part, state
            continue
        escaped = False
        for index, char in enumerate(literal):
            if escaped:
                escaped = False
            elif char == "\\" and state != "'":
                escaped = True
            elif char == "$" and literal[index + 1 : index + 2] == "(" and state in ("", '"'):
                nested.append(state)
                state = ""
            elif char == ")" and state == "" and nested:
                state = nested.pop()
            elif state in ("'", '"'):
                state = "" if char == state else state
            elif state == "" and char in "'\"":
                opens_script = char == "'" and literal[:index].rstrip(" ").endswith("-c")
                state = "-c" if opens_script else char
            elif state == "-c" and char in "'\"":
                state = "" if char == "'" else '-c"'
            elif state == '-c"' and char == '"':
                state = "-c"


def _unsafe(state: str, quoted: bool) -> bool:
    """True when a placeholder in *state* breaks under a ``(`` or a space in its value.

    Raw, it breaks where the shell reads it unquoted; quoted, it breaks inside ``'...'``,
    whose quotes its own close.
    """
    if state == "-c":
        return True
    return (state == "" and not quoted) or (state in ("'", '-c"') and quoted)


def _is_shell_word(node: ast.AST) -> bool:
    word = _const(node)
    return word is not None and word.rsplit("/", 1)[-1] in _SHELLS


def _git_key_is_shell_run(key: str) -> bool:
    return key.rsplit(".", 1)[-1].lower() in _GIT_SHELL_KEYS


def _tail(node: ast.AST) -> str | None:
    """The literal text at the end of *node*: a constant, or an f-string's last literal."""
    if isinstance(node, ast.JoinedStr) and node.values:
        return _const(node.values[-1])
    return _const(node)


class _Scan:
    """Collect each raw temp path in an unquoted word of the module's shell text.

    One walk records the f-strings, sequences and calls that can hold shell text, with
    the function that owns each; the taint is worked out only for a module that has one.
    """

    def __init__(self, source: str, tree: ast.Module) -> None:
        self.found: set[tuple[int, str]] = set()
        self._source = source
        self._tree = tree
        self._taint: _Taint | None = None
        self._scope = 0
        self._bound: dict[int, dict[str, list[ast.JoinedStr]]] = {}
        events: list[tuple[ast.AST, int]] = []
        stack: list[tuple[ast.AST, int]] = [(tree, 0)]
        while stack:
            node, scope = stack.pop()
            if isinstance(node, (ast.JoinedStr, ast.List, ast.Tuple, ast.Call)):
                events.append((node, scope))
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.JoinedStr):
                bound = self._bound.setdefault(scope, {})
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        bound.setdefault(target.id, []).append(node.value)
            inner = id(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else scope
            stack.extend((child, inner) for child in ast.iter_child_nodes(node))
        for node, scope in events:
            self._scope = scope
            if isinstance(node, ast.JoinedStr):
                self._joined(node)
            elif isinstance(node, ast.Call):
                self._call(node)
            else:
                assert isinstance(node, (ast.List, ast.Tuple))
                self._sequence(node.elts)

    def _holds(self, node: ast.AST) -> bool:
        if self._taint is None:
            self._taint = _Taint(self._tree)
        scope = self._scope
        names = self._taint.env(scope)
        return self._taint.holds(node, names, self._taint.cls.get(scope, ""))

    def _report(self, node: ast.expr) -> None:
        self.found.add((node.lineno, ast.get_source_segment(self._source, node) or ""))

    def _text(self, text: ast.JoinedStr) -> None:
        for field, state in _placeholders(text):
            value = field.value
            quoted = _quoted(value)
            carries = self._holds(value) or (quoted and self._holds_inside_quote(value))
            if not carries:
                continue
            if _unsafe(state, quoted):
                self._report(value)

    def _holds_inside_quote(self, node: ast.AST) -> bool:
        return any(
            self._holds(arg)
            for inner in ast.walk(node)
            if _is_quoting(inner)
            for arg in inner.args  # type: ignore[attr-defined]
        )

    def _value(self, node: ast.expr) -> None:
        if isinstance(node, ast.JoinedStr):
            self._text(node)
        elif self._holds(node):
            self._report(node)

    def _shell_arg(self, node: ast.AST) -> None:
        if isinstance(node, ast.JoinedStr):
            self._text(node)
        elif isinstance(node, ast.Name):
            for text in self._bound.get(self._scope, {}).get(node.id, ()):
                self._text(text)

    def _joined(self, node: ast.JoinedStr) -> None:
        head = _const(node.values[0]) if node.values else None
        if head is not None and _SHEBANG.match(head.lstrip()):
            self._text(node)
        literal = ""
        for part in node.values:
            text = _const(part)
            if text is not None:
                literal += text
                continue
            match = _CONFIG_LINE.search(literal)
            if match and _git_key_is_shell_run(match.group(1)):
                assert isinstance(part, ast.FormattedValue)
                if self._holds(part.value):
                    self._report(part.value)
            literal += "\0"

    def _sequence(self, items: list[ast.expr]) -> None:
        if items and _is_shell_word(items[0]):
            for flag, script in zip(items, items[1:]):
                word = _const(flag) or ""
                if word.startswith("-") and word.endswith("c"):
                    self._shell_arg(script)
        for index, item in enumerate(items):
            word = _const(item)
            if word == "config":
                rest = [i for i in items[index + 1 :] if not (_const(i) or "").startswith("-")]
                key = _tail(rest[0]) if rest else None
                if key and len(rest) > 1 and _git_key_is_shell_run(key):
                    self._value(rest[1])
            elif word == "-c" and index + 1 < len(items):
                self._dash_c_assignment(items[index + 1])

    def _dash_c_assignment(self, node: ast.expr) -> None:
        if not isinstance(node, ast.JoinedStr):
            return
        literal = ""
        for part in node.values:
            text = _const(part)
            if text is None:
                key = literal.rpartition("=")[0]
                if key and _git_key_is_shell_run(key):
                    assert isinstance(part, ast.FormattedValue)
                    self._value(part.value)
                return
            literal += text

    def _call(self, node: ast.Call) -> None:
        shell_true = any(
            k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True
            for k in node.keywords
        )
        if node.args and (_call_name(node) in _SHELL_CALLS or shell_true):
            self._shell_arg(node.args[0])
        self._sequence(node.args)


@file_facts.per_text
def scan_source(source: str) -> list[tuple[int, str]]:
    """``(line, expression)`` for each raw temp path in an unquoted word of shell text."""
    tree = ast.parse(source)
    return sorted(_Scan(source, tree).found)


def _is_test_module(relative: str) -> bool:
    parts = relative.split("/")
    in_tests = parts[0] == "test" or (
        relative.startswith("src/kiro_crew/apps/builtins/") and "tests" in parts
    )
    return in_tests and relative.endswith(".py")


@functools.lru_cache(maxsize=1)
def _scan_tree() -> tuple[int, tuple[str, ...]]:
    root = source_corpus.repo_root()
    read = 0
    found: list[str] = []
    with source_corpus.untraced():
        for path, source in source_corpus.texts_with(
            _TMP_NAMES, _SHELL_TEXTS, under=("test", "src/kiro_crew/apps/builtins")
        ):
            relative = path.relative_to(root).as_posix()
            if not _is_test_module(relative):
                continue
            try:
                sites = scan_source(source)
            except (SyntaxError, ValueError):
                continue
            read += 1
            found += [f"{relative}:{line}: {{{expression}}}" for line, expression in sites]
    return read, tuple(found)


@pytest.mark.timeout(_SCAN_TIMEOUT_SECS)
def test_no_test_writes_a_raw_temp_path_into_an_unquoted_shell_word() -> None:
    read, found = _scan_tree()
    assert read > 100, f"the scan read {read} test modules, so it read almost none"
    assert not found, f"quote each with shlex.quote (shell_quoted where cmd.exe reads it): {found}"


_CASES = [
    ('def f(tmp_path):\n    s = f"#!/bin/sh\\necho ran > {tmp_path}/m\\n"\n', [(2, "tmp_path")]),
    ('def f(tmp_path):\n    s = f"#!/bin/sh\\necho ran > {shlex.quote(str(tmp_path))}\\n"\n', []),
    ("def f(tmp_path):\n    s = f'#!/bin/sh\\necho ran > \"{tmp_path}/m\"\\n'\n", []),
    ('def f(n):\n    s = f"#!/bin/sh\\nexit {n}\\n"\n', []),
    (
        'def f(tmp_path):\n    m = tmp_path / "m"\n    s = f"#!/usr/bin/env bash\\nt=$(cat {m})\\n"\n',
        [(3, "m")],
    ),
    ('def f(tmp_path):\n    run(["bash", "-c", f"touch {tmp_path}"])\n', [(2, "tmp_path")]),
    (
        'def f(tmp_path):\n    s = f"touch {tmp_path}"\n    run(["sh", "-c", s])\n',
        [(2, "tmp_path")],
    ),
    ('def f(ws, tmp_path):\n    ws.run_command(f"echo $! > {tmp_path}")\n', [(2, "tmp_path")]),
    (
        'def plant(prog):\n    git("config", "core.fsmonitor", str(prog))\n'
        'def test(tmp_path):\n    plant(tmp_path / "p")\n',
        [(2, "str(prog)")],
    ),
    ('def f(tmp_path):\n    git("config", "core.fsmonitor", shlex.quote(str(tmp_path)))\n', []),
    ('def f(tmp_path):\n    git("config", "gpg.program", str(tmp_path))\n', []),
    (
        'def f(r, tmp_path):\n    git("config", f"remote.{r}.uploadpack", str(tmp_path))\n',
        [(2, "str(tmp_path)")],
    ),
    (
        'def f(tmp_path):\n    git("-c", f"core.sshCommand={tmp_path}", "fetch")\n',
        [(2, "tmp_path")],
    ),
    (
        'def f(tmp_path):\n    s = f"[filter \\"x\\"]\\n\\tclean = {tmp_path}\\n"\n',
        [(2, "tmp_path")],
    ),
    ('def f(tmp_path):\n    s = f"[gpg]\\n\\tprogram = {tmp_path}\\n"\n', []),
    (
        "def f(tmp_path):\n"
        '    git("config", "filter.x.smudge", f"sh -c \'touch {tmp_path}; cat\'")\n',
        [(2, "tmp_path")],
    ),
    (
        "def f(tmp_path):\n"
        '    git("config", "filter.x.smudge", f"sh -c \'touch {shlex.quote(str(tmp_path))}\'")\n',
        [(2, "shlex.quote(str(tmp_path))")],
    ),
    (
        "class H:\n    def __init__(self, root):\n        self.c = root / 'c'\n"
        "    def stub(self):\n        return f'#!/bin/sh\\ncat {self.c}\\n'\n"
        "def test(tmp_path):\n    H(tmp_path)\n",
        [(5, "self.c")],
    ),
    (
        "@pytest.fixture\ndef marker(tmp_path):\n    return tmp_path / 'm'\n"
        "def test(marker):\n    s = f'#!/bin/sh\\ntouch {marker}\\n'\n",
        [(5, "marker")],
    ),
    ('def f(tmp_path):\n    s = f"see {tmp_path} for the log"\n', []),
]


@pytest.mark.parametrize(("source", "expected"), _CASES)
def test_the_scan_flags_each_raw_shape_and_passes_each_quoted_one(
    source: str, expected: list[tuple[int, str]]
) -> None:
    assert scan_source(source) == expected
    assert not expected or any(word.search(source) for word in _SHELL_TEXTS)


def test_the_scan_reads_this_module() -> None:
    relative = Path(__file__).resolve().relative_to(source_corpus.repo_root()).as_posix()
    assert _is_test_module(relative)
