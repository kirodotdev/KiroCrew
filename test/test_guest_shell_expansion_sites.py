"""Each shell variable a guest command expands outside double quotes is listed here.

Kiro Crew runs shell text in a session's remote guest (a Coder workspace, a boxd
machine, a sprite, a persistent VM) through ``coder/remote_worker.py`` and the
modules that import it. The guest shell splits an unquoted expansion at every space
and globs it, so a ``$HOME`` that is not inside ``"..."``, or a variable built from
it, is split on a guest whose login home holds a space: ``/bin/sh`` is then handed
the part of the home before the space as its script. This test lists each unquoted
expansion with what it holds, so a new one fails until it is quoted or listed.

The scan reads every string literal and f-string in those modules that spells a
``$`` expansion, except a string that is a statement of its own (a docstring). An
f-string field naming a module constant that holds a plain string, such as
``WORKER_DIR``, reads as that string; any other field reads as one plain word, since
the fields are validated names, numbers and ``shlex`` output. Each string is read on
its own and must close every quote and substitution it opens, or it is reported. The
scan cannot see a command built with ``%`` or ``.format``, a quote opened in a
string holding no ``$`` and closed in the next one, or guest shell text in a module
that does not import ``remote_worker``.
"""

from __future__ import annotations

import ast
import functools
import string

import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="guest_shell_expansion_sites")

_REMOTE_WORKER = "coder/remote_worker.py"
#: The variable a finding names when its string leaves a quote or substitution open.
_UNCLOSED = "<unclosed>"

#: ``(file under src/kiro_crew, scope, variable)``: what the unquoted expansion holds.
_LISTED_UNQUOTED = {
    (_REMOTE_WORKER, "WORKER_DIR", "HOME"): "a fragment each command splices inside quotes",
    (_REMOTE_WORKER, "_start_command", "L"): "empty or setsid, a command word split on purpose",
    (_REMOTE_WORKER, "_start_command", "i"): "the start wait's loop counter",
}

_NAME_START = frozenset(string.ascii_letters + "_")
_NAME_CHARS = _NAME_START | frozenset(string.digits)
#: Special parameters that hold a pid, a count, a status or the shell's flags.
_NUMBER_SPECIALS = frozenset("!#?$-")
#: Special parameters that hold arguments, which can hold a path.
_ARGUMENT_SPECIALS = frozenset(string.digits + "@*")
#: The characters after which an unquoted ``#`` starts a comment.
_WORD_BREAKS = frozenset(" \t\n;&|()")
#: The characters a backslash escapes inside double quotes.
_DOUBLE_QUOTE_ESCAPES = frozenset('$`"\\\n')
#: The node types of a literal; one standing as a statement is a docstring.
_LITERALS = (ast.Constant, ast.JoinedStr)


def _name_end(text: str, start: int) -> int:
    """The index past the parameter name at *start*: an identifier or one special."""
    end = start
    if text[end : end + 1] and text[end] in _NAME_START:
        while end < len(text) and text[end] in _NAME_CHARS:
            end += 1
        return end
    special = text[end : end + 1]
    return end + 1 if special and special in _ARGUMENT_SPECIALS | _NUMBER_SPECIALS else end


def _skip_arithmetic(text: str, start: int) -> int:
    """The index past the ``((...))`` at *start*, or -1: nothing in it is split."""
    depth = 0
    for index in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        if depth == 0:
            return index + 1
    return -1


def _dollar(text: str, start: int, quoted: bool, found: list[tuple[str, bool]]) -> int:
    """Read the expansion whose ``$`` is at *start*; return the index past it, or -1."""
    after = text[start + 1 : start + 2]
    if text.startswith("((", start + 1):
        return _skip_arithmetic(text, start + 1)
    if after == "(":
        return _read(text, start + 2, ")", False, found)
    if after == "{":
        is_length = text[start + 2 : start + 3] == "#"
        name_start = start + 3 if is_length else start + 2
        name_end = _name_end(text, name_start)
        name = text[name_start:name_end]
        if name and not is_length and name[0] not in _NUMBER_SPECIALS:
            found.append((name, quoted))
        return _read(text, name_end, "}", quoted, found)
    name_end = _name_end(text, start + 1)
    name = text[start + 1 : name_end]
    if name and name[0] not in _NUMBER_SPECIALS:
        found.append((name, quoted))
    return max(name_end, start + 1)


def _read(text: str, start: int, until: str, quoted: bool, found: list[tuple[str, bool]]) -> int:
    """Read *text* from *start* to the *until* character that closes this context.

    Returns the index past it, ``len(text)`` at the top level, or -1 when *text* ends
    first. Each parameter expansion is added to *found* with whether it is quoted.
    """
    index, depth = start, 0
    while index < len(text):
        char = text[index]
        if char == until and depth == 0:
            return index + 1
        if char == "\\":
            escapes = not quoted or text[index + 1 : index + 2] in _DOUBLE_QUOTE_ESCAPES
            index += 2 if escapes else 1
        elif char == '"':
            index = _read(text, index + 1, '"', True, found)
        elif char == "'" and not quoted:
            close = text.find("'", index + 1)
            index = close + 1 if close >= 0 else -1
        elif char == "`":
            index = _read(text, index + 1, "`", False, found)
        elif char == "$":
            index = _dollar(text, index, quoted, found)
        elif char == "#" and not quoted and (index == 0 or text[index - 1] in _WORD_BREAKS):
            close = text.find("\n", index)
            index = close if close >= 0 else len(text)
        else:
            if until == ")" and char in "()":
                depth += 1 if char == "(" else -1
            index += 1
        if index < 0:
            return -1
    return -1 if until else len(text)


def _expansions(text: str) -> tuple[list[tuple[str, bool]], bool]:
    """Each ``(variable, quoted)`` expansion in *text*, and whether *text* closes
    every quote and substitution it opens."""
    found: list[tuple[str, bool]] = []
    return found, _read(text, 0, "", False, found) == len(text)


def _constants(tree: ast.Module) -> dict[str, str]:
    """The module's top-level ``NAME = "text"`` constants."""
    constants: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant):
            if isinstance(value.value, str):
                constants[target.id] = value.value
    return constants


def _remote_worker_imports(tree: ast.Module) -> tuple[bool, dict[str, str], set[str]]:
    """Whether *tree* imports ``remote_worker``, the names it imports from it (local
    name to its name there) and the local names bound to the module itself."""
    imports, names, modules = False, {}, set()
    for node in source_corpus.iter_statements(tree):
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").rsplit(".", 1)[-1] == "remote_worker":
                imports = True
                names.update({alias.asname or alias.name: alias.name for alias in node.names})
            for alias in node.names:
                if alias.name == "remote_worker":
                    imports = True
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.rsplit(".", 1)[-1] == "remote_worker":
                    imports = True
                    modules.add(alias.asname or alias.name)
    return imports, names, modules


def _string_nodes(tree: ast.Module) -> list[tuple[str, ast.Constant | ast.JoinedStr]]:
    """``(scope, node)`` for each string and f-string that is not a statement of its own.

    The scope is the enclosing function or class, or the target of a top-level
    assignment.
    """
    found: list[tuple[str, ast.Constant | ast.JoinedStr]] = []
    pending: list[tuple[ast.AST, str]] = [(tree, "")]
    while pending:
        node, scope = pending.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Expr) and isinstance(child.value, _LITERALS):
                continue
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                pending.append((child, f"{scope}.{child.name}" if scope else child.name))
            elif isinstance(child, ast.JoinedStr) or (
                isinstance(child, ast.Constant) and isinstance(child.value, str)
            ):
                found.append((scope or "<module>", child))
            else:
                child_scope = scope
                if node is tree and isinstance(child, ast.Assign) and len(child.targets) == 1:
                    target = child.targets[0]
                    child_scope = target.id if isinstance(target, ast.Name) else scope
                elif node is tree and isinstance(child, ast.AnnAssign):
                    target = child.target
                    child_scope = target.id if isinstance(target, ast.Name) else scope
                pending.append((child, child_scope))
    return found


def _unquoted(tree: ast.Module, worker_constants: dict[str, str]) -> set[tuple[str, str]]:
    """``(scope, variable)`` for each unquoted expansion in *tree*'s shell text."""
    own = _constants(tree)
    _imports, imported, worker_modules = _remote_worker_imports(tree)

    def field_text(field: ast.FormattedValue) -> str:
        value = field.value
        if field.conversion != -1 or field.format_spec is not None:
            return "_"
        if isinstance(value, ast.Name) and value.id in own:
            return own[value.id]
        if isinstance(value, ast.Name) and value.id in imported:
            return worker_constants.get(imported[value.id], "_")
        if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
            if value.value.id in worker_modules:
                return worker_constants.get(value.attr, "_")
        return "_"

    found: set[tuple[str, str]] = set()
    for scope, node in _string_nodes(tree):
        if isinstance(node, ast.Constant):
            text = str(node.value)
        else:
            text = "".join(
                str(part.value) if isinstance(part, ast.Constant) else field_text(part)
                for part in node.values
                if isinstance(part, (ast.Constant, ast.FormattedValue))
            )
        if "$" not in text:
            continue
        expansions, closed = _expansions(text)
        found |= {(scope, name) for name, quoted in expansions if not quoted}
        if not closed:
            found.add((scope, _UNCLOSED))
    return found


@functools.lru_cache(maxsize=1)
def _scan() -> frozenset[tuple[str, str, str]]:
    """``(file, scope, variable)`` for each unquoted expansion in guest shell text."""
    root = source_corpus.src_root()
    worker_text = (root / _REMOTE_WORKER).read_text(encoding="utf-8")
    worker_constants = _constants(ast.parse(worker_text))
    found: set[tuple[str, str, str]] = set()
    with source_corpus.untraced():
        candidates = source_corpus.parsed_candidates(require_any=("remote_worker", "RemoteShell"))
        for path, _text, tree in candidates:
            relative = path.relative_to(root).as_posix()
            if relative != _REMOTE_WORKER and not _remote_worker_imports(tree)[0]:
                continue
            found |= {(relative, *site) for site in _unquoted(tree, worker_constants)}
    return frozenset(found)


_SAMPLE = '''
from kiro_crew.coder.remote_worker import WORKER_DIR

LAUNCH = 'W="/bin/sh $R"; nohup $L $W & i=$((i+1)); [ $i -gt 3 ]'


def dial():
    """Run the worker from $HOME."""
    return f"python3 {WORKER_DIR}/worker.py attach"


def browse(root):
    return f'cd "{WORKER_DIR}" && exec "${{SHELL:-/bin/sh}}" -l {shlex.quote(root)}'


def diagnose():
    return 'kill -0 "$(cut -d" " -f2 "$S/x.port")" && echo "${XDG:-/run/$(id -u)}"'


def unclosed():
    return 'echo "$HOME'
'''


def test_every_unquoted_expansion_in_guest_shell_text_is_listed() -> None:
    # The scan's reading of a known sample first: a wrong reading would pass anything.
    sample = _unquoted(ast.parse(_SAMPLE), {"WORKER_DIR": "$HOME/.kirocrew-worker"})
    assert sample == {
        ("LAUNCH", "L"),
        ("LAUNCH", "W"),
        ("LAUNCH", "i"),
        ("dial", "HOME"),
        ("unclosed", _UNCLOSED),
    }
    found = _scan()
    unlisted = sorted(found - _LISTED_UNQUOTED.keys())
    no_longer_found = sorted(_LISTED_UNQUOTED.keys() - found)
    assert not unlisted, f"quote these, or list them with what they hold: {unlisted}"
    assert not no_longer_found, f"drop these from _LISTED_UNQUOTED: {no_longer_found}"
