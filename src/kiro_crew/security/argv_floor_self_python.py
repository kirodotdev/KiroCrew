"""The self floors' reading of a Python program on stdin: which bodies only store or print.

A ``python -`` body (or a stored script ``python`` runs) is data to the mint and kill
floors only when every statement provably runs nothing: :func:`_python_body_is_data`
parses it with :mod:`ast` against an allowlist. The heredoc data view in
``argv_floor_self`` asks this module; this module asks nothing of the floors.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import ast
import builtins
import io
import re
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .shell_commands import ShellCommand

#: The call names a ``python -`` body may invoke as a top-level statement and still
#: be inert: ``print`` writes to stdout; a ``Path(...)`` / ``open(...)`` write stores
#: text. Any other call (``os.system``, ``pickle.loads``, ``getattr``, ``exec`` …)
#: can run text built at run time, so a body that holds one keeps the floor's read.
_PYTHON_INERT_CALL_NAMES = frozenset({"print", "open"})
_PYTHON_WRITE_METHODS = frozenset({"write", "write_text", "write_bytes", "writelines"})


def _ast_arg_is_constant(node: "ast.AST") -> bool:
    """True if *node* is a literal: a constant, or a list/tuple/set/dict of literals.

    A keyword or f-string whose value is built from a call is not constant, so a
    ``write_text(f"{os.system(x)}")`` argument fails here and the body is not data.
    """
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_ast_arg_is_constant(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            k is not None and _ast_arg_is_constant(k) and _ast_arg_is_constant(v)
            for k, v in zip(node.keys, node.values)
        )
    if isinstance(node, ast.JoinedStr):  # f-string: inert only if every piece is
        for v in node.values:
            if isinstance(v, ast.Constant):
                continue
            # A replacement field: its value AND its (possibly nested) format spec must
            # both be constant -- ``f"{1:{os.system(x)}}"`` hides a call in the spec.
            if not isinstance(v, ast.FormattedValue) or not _ast_arg_is_constant(v.value):
                return False
            if v.format_spec is not None and not _ast_arg_is_constant(v.format_spec):
                return False
        return True
    return False


#: Constructors a ``python -`` body may call and still be inert: they build a path
#: or file handle, they run nothing. A write goes through :data:`_PYTHON_WRITE_METHODS`.
_PYTHON_INERT_CTORS = frozenset({"path", "open", "pathlib"})


def _ast_call_is_inert(call: "ast.Call") -> bool:
    """True if *call* only prints or writes, with inert arguments.

    ``print(...)`` / ``open(...)`` by bare name, and a ``<obj>.write*(...)`` where
    *obj* is an inert expression (``Path("x").write_text("y")``,
    ``open("x").write("y")``). Every argument is checked by :func:`_ast_expr_is_inert`,
    so no argument can carry a value a run-time call produced.
    """
    func = call.func
    if isinstance(func, ast.Name):
        ok_target = func.id in _PYTHON_INERT_CALL_NAMES
    elif isinstance(func, ast.Attribute) and func.attr in _PYTHON_WRITE_METHODS:
        ok_target = _ast_expr_is_inert(func.value)
    else:
        return False
    if not ok_target:
        return False
    args = [*call.args, *(kw.value for kw in call.keywords)]
    return all(_ast_expr_is_inert(a.value if isinstance(a, ast.Starred) else a) for a in args)


def _ast_expr_is_inert(node: "ast.AST") -> bool:
    """True if evaluating *node* reaches no run-time program.

    A literal, a name, an attribute READ of an inert expression, or a call that is
    ONLY a ``Path(...)`` / ``open(...)`` constructor or an inert ``print`` / write.
    Any other call -- a bare name call, a method call that is not a write
    (``os.system(...)``, ``x.decode()``) -- is NOT inert, so it can never ride on an
    assignment's right-hand side or a write's argument.
    """

    if _ast_arg_is_constant(node) or isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Attribute):
        return _ast_expr_is_inert(node.value)
    if isinstance(node, ast.BinOp):  # "a" + str(path) style joins of inert parts
        return _ast_expr_is_inert(node.left) and _ast_expr_is_inert(node.right)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_ast_expr_is_inert(elt) for elt in node.elts)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in _PYTHON_INERT_CTORS:
            # Path(...) / open(...) build a path or handle and run nothing; its own
            # arguments are checked here and nowhere else.
            args = [*node.args, *(kw.value for kw in node.keywords)]
            return all(
                _ast_expr_is_inert(a.value if isinstance(a, ast.Starred) else a) for a in args
            )
        # ``print(...)`` / ``<inert>.write*(...)``: _ast_call_is_inert already checked
        # every argument, so it is NOT re-walked here (that double walk is exponential
        # in nesting depth -- GPT 6.1 F3).
        return _ast_call_is_inert(node)
    return False


#: The command as submitted while a floor reads its lower-cased copy, so a
#: ``python -`` body's declared codec decodes the text Python gets (``deny_gate``).
_SUBMITTED_TEXT: "ContextVar[str | None]" = ContextVar("self_floor_submitted_text", default=None)


def _submitted_body(text_lower: str, start: int, end: int) -> "str | None":
    """The ``[start:end]`` span of the submitted text, when *text_lower* is its copy."""
    submitted = _SUBMITTED_TEXT.get()
    if submitted is None or submitted == text_lower or len(submitted) != len(text_lower):
        return None
    if submitted.lower() != text_lower:
        return None
    return submitted[start:end]


#: A PEP 263 source-encoding declaration, with the name it gives. CPython takes the
#: first ``coding:`` / ``coding=`` followed by at least one name character, and
#: only ASCII letters, digits, ``-``, ``_`` and ``.`` are name characters to it.
_PYTHON_COOKIE_RE = re.compile(r"coding[:=][ \t]*([-A-Za-z0-9_.]*)")
#: A line Python reads a declaration on: only blanks before its ``#``.
_PYTHON_COMMENT_LINE_RE = re.compile(r"[ \t\f]*#")


def _python_declared_coding(lines: "list[str]") -> "str | None":
    """The encoding name CPython takes from *lines*, or None when none is declared.

    As CPython reads it: line 1, then line 2 only when line 1 is blank or a comment
    and declares nothing; on a line that opens with a ``#`` after blanks only, the
    first ``coding:`` / ``coding=`` followed by a name, so one with no name is
    skipped and a later one on the line is ignored.
    """
    for number, line in enumerate(lines[:2]):
        comment = _PYTHON_COMMENT_LINE_RE.match(line)
        if comment is not None:
            for match in _PYTHON_COOKIE_RE.finditer(line, comment.end()):
                if match.group(1):
                    return match.group(1)
        elif number == 0 and line.strip(" \t\f"):
            return None  # a code line 1: Python reads no declaration on line 2
    return None


def _python_normal_coding_name(name: str) -> str:
    """*name* as CPython's tokenizer normalises a declared encoding before using it.

    Its first 12 characters, lower-cased with ``_`` read as ``-``, map ``utf-8`` or a
    ``utf-8-`` suffix form (an editor's ``utf-8-unix``) to ``utf-8``, and ``latin-1``,
    ``iso-8859-1`` or ``iso-latin-1``, bare or with a ``-`` suffix, to
    ``iso-8859-1``; any other name is used as written.
    """
    head = name[:12].replace("_", "-").lower()
    if head == "utf-8" or head.startswith("utf-8-"):
        return "utf-8"
    latin = ("latin-1", "iso-8859-1", "iso-latin-1")
    if head in latin or head.startswith(tuple(f"{n}-" for n in latin)):
        return "iso-8859-1"
    return name


def _python_decoded_texts(body: str) -> "list[str] | None":
    """The texts Python may run for *body* beside *body* itself, or None if unknown.

    Python reads a program on stdin as UTF-8 unless it declares another encoding,
    and :mod:`ast` reads the text already decoded, so only a declaration can make the
    two differ (a body with a BOM does not parse, so is never data). The lines are
    split where Python's tokenizer ends them, at ``\\r\\n``, ``\\r`` or ``\\n``.
    The declared codec decodes the body's UTF-8 bytes through the same text
    reader Python uses; the decoded text, when it differs from *body* is returned for the
    caller to classify too. A codec :func:`codecs.lookup` cannot resolve, or one that
    cannot decode the text, gives None: what Python runs is not known.
    """
    name = _python_declared_coding(re.split(r"\r\n|\r|\n", body))
    if name is None:
        return []
    try:
        raw = io.BytesIO(body.encode("utf-8"))
        codec = _python_normal_coding_name(name)
        text = io.TextIOWrapper(raw, encoding=codec, newline="").read()
    except (LookupError, ValueError, TypeError):
        return None  # an unknown codec, or text it cannot decode (UnicodeError)
    return [text] if text != body else []


def _python_body_is_data(body: str, cased: "str | None" = None) -> bool:
    """True if every statement of a Python program on stdin only stores or prints.

    Parsed with :mod:`ast`, an ALLOWLIST of provably inert statements: an import that
    rebinds no accepted name, an assignment whose value evaluates no run-time program
    and whose target is not an accepted name, and a bare ``print`` / ``open`` /
    ``Path(...).write*`` call on inert arguments. A body with any other call
    (``os.system``, ``pickle.loads``, ``getattr``, ``exec``), a name that shadows
    ``print`` / ``open`` / ``path`` (``from os import system as print`` -- GPT 6.1
    F1), a decorator, a function or class body, or a syntax error keeps the floor's
    old read. Python has no backtick of its own, but an opaque call can reach a shell
    at run time, so the name is matched identical and lower-cased (the floor
    lower-cases its input). A parse or a classification that exhausts the recursion
    limit (a deeply nested expression -- GPT 6.1 F2) is treated as not data, never as
    a crash, and the tree is capped first so the walk is bounded. Python applies a
    source-encoding declaration to a program on stdin too, and :mod:`ast` reading the
    decoded text does not, so when a declared codec decodes the body to other text
    that text must pass too, and a codec that is unknown or cannot decode the body
    keeps it (:func:`_python_decoded_texts`). *cased* is *body* as submitted when
    *body* is its lower-cased copy: Python decodes the bytes as written, so the
    declared codec decodes *cased*, and the decoded text is then read lower-cased as
    *body* is.
    """
    if cased is None:
        decoded = _python_decoded_texts(body)
    else:
        decoded = _python_decoded_texts(cased)
        decoded = None if decoded is None else [text.lower() for text in decoded]
    if decoded is None:
        return False
    return all(_python_text_is_inert(text) for text in (body, *decoded))


def _python_text_is_inert(body: str) -> bool:
    """True if every statement of *body*, read as already decoded text, only stores
    or prints (the allowlist :func:`_python_body_is_data` describes)."""
    try:
        tree = ast.parse(body)
        if sum(1 for _ in ast.walk(tree)) > _PYTHON_BODY_NODE_CAP:
            return False  # too large to classify cheaply: keep the old read
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                if _import_rebinds_accepted_name(stmt):
                    return False
                continue
            if isinstance(stmt, ast.Pass):
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                if _assign_target_rebinds(stmt):
                    return False  # a later print(...) could call the rebound target
                # An annotation is evaluated at run time (``x: os.system('…') = 1``).
                annotation = getattr(stmt, "annotation", None)
                if annotation is not None and not _ast_expr_is_inert(annotation):
                    return False
                value = stmt.value
                if value is None or _ast_expr_is_inert(value):
                    continue
                return False
            if isinstance(stmt, ast.Expr):
                node = stmt.value
                if _ast_arg_is_constant(node):  # a bare literal or docstring
                    continue
                if isinstance(node, ast.Call) and _ast_call_is_inert(node):
                    continue
                return False
            return False  # if/for/while/def/class/with/try/import-star etc.
    except (SyntaxError, ValueError, RecursionError):
        return False
    return True


#: Builtins that run code or reach a module without an import statement.
_PYTHON_REACHING_BUILTINS = frozenset(
    {"exec", "eval", "compile", "getattr", "globals", "locals", "vars", "breakpoint", "help"}
)


#: Frame, code and traceback attributes that lead to a frame's builtins or globals.
#: It holds the frame, code and traceback names of ``FORBIDDEN_ATTRS`` in
#: ``workflows/validate.py`` and is kept here so the security package imports no
#: workflow module; a name added there belongs here too. Any word holding ``__`` is
#: refused on its own, so the dunder names of that list need no entry.
_PYTHON_FRAME_ATTRS = frozenset(
    {"f_builtins", "f_globals", "f_locals", "f_back", "f_code", "f_trace"}
    | {"tb_frame", "tb_next", "func_globals", "func_code", "func_builtins"}
    | {"gi_frame", "cr_frame", "ag_frame", "gi_code", "cr_code", "ag_code"}
    | {"gi_yieldfrom", "cr_await", "ag_await"}
)


def _python_escape_word(word: str) -> bool:
    """True if *word* names or spells a route to a module without an import."""
    return (
        "__" in word
        or word in _PYTHON_REACHING_BUILTINS
        or any(attr in word for attr in _PYTHON_FRAME_ATTRS)
    )


#: Builtins a body may name and call and still only compute or print data: none runs
#: code, opens a file, or calls a callable it is handed.
_PYTHON_DATA_BUILTINS = frozenset(
    {"print", "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple"}
    | {"range", "enumerate", "zip", "sorted", "reversed", "min", "max", "sum", "abs"}
    | {"round", "repr", "any", "all", "chr", "ord"}
)

#: Method names a body may call: str, list and dict methods that only compute data.
#: ``format`` and ``format_map`` are not here: a field may look up an attribute
#: whose name is built at run time.
_PYTHON_DATA_METHODS = frozenset(
    {"index", "rindex", "find", "rfind", "count", "split", "rsplit", "splitlines"}
    | {"join", "replace", "strip", "lstrip", "rstrip", "startswith", "endswith"}
    | {"lower", "upper", "partition", "rpartition", "append", "extend", "insert"}
    | {"pop", "remove", "get", "keys", "values", "items", "sort"}
)


def _python_calls_resolve(tree: "ast.AST", *, unbound_names_raise: bool = False) -> bool:
    """True if every call in *tree* has a target known to handle data only.

    A call target resolves when it is a builtin of :data:`_PYTHON_DATA_BUILTINS` the
    body never binds, a method of :data:`_PYTHON_DATA_METHODS`, a function or class the
    body defines (whose own calls are checked here too), or, only with
    *unbound_names_raise*, a name the body never binds and no builtin of this Python 3
    carries (Python 3 raises ``NameError`` and calls nothing; Python 2 has builtins
    this one lacks, so the caller sets it only for a ``python3`` program). Any other
    target -- a name bound by an assignment or parameter, a subscript, a call result,
    a decorator, a ``metaclass=`` -- is unresolved, and so is a load of any builtin
    outside the data set, so no other builtin is reached through an alias.
    """
    builtin_names = frozenset(dir(builtins))
    defined: "set[str]" = set()
    bound: "set[str]" = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.decorator_list or getattr(node, "keywords", None):
                return False
            defined.add(node.name)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
    for node in ast.walk(tree):
        # A store or delete of a builtin's name reads nothing; a later load of it does.
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in builtin_names and (
                node.id not in _PYTHON_DATA_BUILTINS or node.id in bound | defined
            ):
                return False
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr not in _PYTHON_DATA_METHODS:
                return False
        elif isinstance(func, ast.Name):
            if func.id in bound:
                return False
            if func.id not in defined | builtin_names and not unbound_names_raise:
                return False
        else:
            return False
    return True


def _python_body_reaches_no_process(body: str, *, unbound_names_raise: bool = False) -> bool:
    """True if *body* passes a name and string filter for Python that reaches no module.

    It is a heuristic, not a proof that no process can start. The body is ASCII with
    no source-encoding line, parses, imports nothing, and has no ``match`` statement (a
    class pattern binds attributes by keyword: ``case E(__traceback__=t)``). No name,
    attribute, keyword, string or bytes anywhere in it holds a dunder
    (``().__class__``, ``f_builtins['__import__']``), a frame attribute of
    :data:`_PYTHON_FRAME_ATTRS` or a builtin of :data:`_PYTHON_REACHING_BUILTINS`. The
    filter rests on the premise that a program without those reaches no module that
    runs a command. Every string field of every node is read, so a node kind not named
    here still fails closed. Every call must also have a target known to handle
    data only (:func:`_python_calls_resolve`, which passes *unbound_names_raise* on);
    an unresolved target keeps the refusal.
    """
    # Python decodes a program it reads by its source encoding, which ``ast.parse`` of
    # a string ignores: so a coding line, or any byte a decoding could read otherwise,
    # leaves the parsed text unproven.
    if not body.isascii():
        return False
    if _python_declared_coding(re.split(r"\r\n|\r|\n", body)) is not None:
        return False
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError, RecursionError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Match)):
            return False
        for _field, value in ast.iter_fields(node):
            words = value if isinstance(value, list) else [value]
            for word in words:
                if isinstance(word, bytes):
                    word = word.decode("latin-1")
                if isinstance(word, str) and _python_escape_word(word):
                    return False
    return _python_calls_resolve(tree, unbound_names_raise=unbound_names_raise)


#: An ``ast.walk`` node count above which a ``python -`` body is not classified but
#: kept under the old read: a deep tree is unusual for a data script and bounds the
#: recursive inert walk well under the recursion limit.
_PYTHON_BODY_NODE_CAP = 2000


#: Names that, once rebound, let a later ``print(...)`` / ``open(...)`` / ``Path(...)``
#: call reach something other than the inert builtin the allowlist assumes.
_PYTHON_ACCEPTED_NAMES = _PYTHON_INERT_CALL_NAMES | _PYTHON_INERT_CTORS


def _import_rebinds_accepted_name(stmt: "ast.AST") -> bool:
    """True if an import binds an accepted name to something other than its builtin.

    ``from os import system as print`` makes a later ``print(...)`` run ``os.system``;
    ``import os as open`` shadows ``open``. An ``as`` alias onto an accepted name is
    always a rebind. A plain import whose bound leaf is accepted (``import print``) is
    one too, with the single exception of ``from pathlib import Path`` -- the real
    inert path type the allowlist expects. Names are matched lower-cased, as the floor
    lower-cases its whole input before this runs."""
    module = getattr(stmt, "module", None)  # ImportFrom source, else None
    for alias in getattr(stmt, "names", []):
        if alias.asname and alias.asname in _PYTHON_ACCEPTED_NAMES:
            return True
        if alias.asname:
            continue  # aliased to a non-accepted name: shadows nothing here
        leaf = alias.name.split(".")[0]
        if leaf in _PYTHON_ACCEPTED_NAMES and not (module == "pathlib" and alias.name == "path"):
            return True
    return False


def _assign_target_rebinds(stmt: "ast.AST") -> bool:
    """True unless every assignment target is a bare local ``ast.Name`` that is not an
    accepted name.

    A tuple/list/starred target (``print, _ = os.system, 0``) can rebind an accepted
    name, and an attribute or subscript target (``builtins.print = os.system``,
    ``d['x'] = ...``) mutates an object the allowlist cannot track, so any target that
    is not a plain non-accepted ``Name`` keeps the body under the old read."""
    targets = getattr(stmt, "targets", None) or [getattr(stmt, "target", None)]

    def _bad(target: "ast.AST | None") -> bool:
        if isinstance(target, (ast.Tuple, ast.List)):
            return any(_bad(elt) for elt in target.elts)
        if isinstance(target, ast.Starred):
            return _bad(target.value)
        if isinstance(target, ast.Name):
            return target.id in _PYTHON_ACCEPTED_NAMES
        return True  # Attribute, Subscript, or anything unexpected: not provably safe

    return any(_bad(t) for t in targets)


#: ``python3`` or ``python3.N``: an interpreter word that names Python 3.
_PYTHON3_WORD_RE = re.compile(r"python3(?:\.[0-9]+)?\Z")


#: Programs besides Python 3 that a line read here may run: the plain ``cd`` and the
#: ``cat`` store the data view accepts. Neither runs another command.
_PYTHON3_LINE_PROGRAMS = frozenset({"cd", "cat"})
#: A program word of plain characters only: no quote, expansion, glob or assignment.
_PLAIN_PROGRAM_WORD_RE = re.compile(r"[A-Za-z0-9_./+-]+\Z")


def _runs_python3_only(commands: "list[ShellCommand]", duration: "re.Pattern[str]") -> bool:
    """True if every command of *commands* runs ``python3``, ``python3.N``, ``cd`` or ``cat``.

    Only the program word of each command is read, after an optional ``timeout
    DURATION`` (*duration* matches the duration); operands such as a ``src/python`` path are not. A bare ``python`` may
    be Python 2 on some hosts, and a word this cannot place (a quote, an expansion, an
    assignment, a wrapper such as ``env`` or ``xargs``) is not known to be Python 3,
    so either gives False. At least one Python 3 command must be present.
    """
    seen = False
    for cmd in commands:
        words = [word.raw for word in cmd.argv]
        if not words and not cmd.heredocs:
            continue  # the empty command after a final separator runs nothing
        if len(words) >= 3 and words[0] == "timeout" and duration.match(words[1]):
            words = words[2:]
        if not words or not _PLAIN_PROGRAM_WORD_RE.match(words[0]):
            return False
        name = words[0].rsplit("/", 1)[-1]
        if _PYTHON3_WORD_RE.match(name):
            seen = True
        elif words[0] not in _PYTHON3_LINE_PROGRAMS:
            return False
    return seen
