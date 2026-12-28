"""The delete, write, network, cloud and program-start calls of Python source.

Read with :mod:`ast` only; nothing is imported or run. A statement with none of them
is reported as not recognised, never as harmless.
"""

from __future__ import annotations

import ast
import collections
import warnings
from typing import Any, NamedTuple

#: Names and attributes that can rebind a name without spelling a store of it.
_REBINDERS = frozenset(
    {
        "globals",
        "locals",
        "vars",
        "exec",
        "eval",
        "setattr",
        "__setattr__",
        "getattr",
        "__import__",
        "__builtins__",
        "builtins",
        "__dict__",
        "modules",
    }
)


class Effect(NamedTuple):
    """One recognised call: a message id, its arguments, and what it destroys."""

    key: str
    args: dict[str, str]
    #: Higher is worse; the statement's heading is its worst effect.
    rank: int
    #: What an irreversible call deletes (a ``noun`` of the card), else "".
    noun: str = ""
    #: The call starts something whose content was not read.
    unchecked: bool = False


class Statement(NamedTuple):
    first: int  # 1-based line numbers, inclusive
    last: int
    effects: tuple[Effect, ...]


_DELETE_ATTRS = frozenset({"remove", "unlink", "rmdir", "rmtree", "removedirs"})
_RUN_CALLS = frozenset(
    {
        "os.system", "os.popen", "subprocess.run", "subprocess.call", "subprocess.check_call",
        "subprocess.check_output", "subprocess.Popen", "eval", "exec",
    }
)  # fmt: skip
_NETWORK_ROOTS = frozenset({"requests", "httpx", "urllib", "aiohttp", "socket"})
_CLOUD_DELETES = ("delete_", "terminate_", "deregister_", "purge_", "destroy_")
#: Modules whose ``open`` takes the path first and the mode second.
_PATH_FIRST_OPEN = frozenset({"open", "io.open", "builtins.open", "codecs.open", "gzip.open",
                              "bz2.open", "lzma.open", "tarfile.open"})  # fmt: skip
#: Calls that change nothing outside the process. Any other unrecognised call is
#: reported as not checked.
_HARMLESS = frozenset(
    {"len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "range",
     "enumerate", "zip", "sorted", "reversed", "min", "max", "sum", "abs", "round", "repr",
     "format", "isinstance", "any", "all", "exit", "Path", "pathlib.Path", "json.loads",
     "json.dumps", "json.load", "json.dump", "time.time", "time.sleep", "datetime.now",
     "datetime.datetime.now", "re.compile", "re.match", "re.search", "re.sub",
     "re.findall", "os.path.join", "os.path.exists", "os.path.basename",
     "os.path.dirname", "os.path.isfile", "os.path.isdir", "os.path.expanduser",
     "os.getenv", "os.environ.get", "sys.stdout.write", "sys.stderr.write"}
)  # fmt: skip
_HARMLESS_METHODS = frozenset(
    {"strip", "lstrip", "rstrip", "split", "rsplit", "splitlines", "join", "format",
     "startswith", "endswith", "lower", "upper", "get", "items", "keys", "values", "append",
     "extend", "add", "count", "index", "isoformat", "decode", "encode", "read", "readline",
     "readlines", "write", "writelines", "flush", "close", "exists", "is_file", "is_dir",
     "get_paginator", "paginate", "get_waiter", "wait"}
)  # fmt: skip


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _name(node.func)
    return ""


def _text(node: ast.AST | None, constants: dict[str, str]) -> str:
    """A literal string, or one a module-level name was given; else ""."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id, "")
    if (
        isinstance(node, ast.Call)
        and _name(node.func).split(".")[-1] == "Path"
        and len(node.args) == 1
    ):
        return _text(node.args[0], constants)
    return ""


def _effect(
    call: ast.Call,
    constants: dict[str, str],
    defined: frozenset[str] = frozenset(),
    imported: frozenset[str] = frozenset(),
) -> Effect | None:
    name = _name(call.func)
    last = name.rsplit(".", 1)[-1]
    first = call.args[0] if call.args else None
    target = _text(first, constants)
    receiver = _text(call.func.value, constants) if isinstance(call.func, ast.Attribute) else ""
    if name in _RUN_CALLS:
        if isinstance(first, ast.List) and first.elts:
            words = [_text(item, constants) for item in first.elts]
            shown = " ".join(word or "…" for word in words)
        else:
            shown = target
        if shown:
            return Effect("run", {"name": shown}, 80, unchecked=True)
        return Effect("run_unknown", {}, 80, unchecked=True)
    if last in _DELETE_ATTRS and (name.startswith(("os.", "shutil.")) or last != "remove"):
        path = target if name.startswith(("os.", "shutil.")) else receiver
        key = "delete_path" if path else "delete_files"
        return Effect(key, {"path": path} if path else {}, 100, noun="files")
    if last.startswith(_CLOUD_DELETES):
        return Effect("cloud_delete", {"name": last}, 95, noun="cloud_resource")
    if last == "send_command":
        return Effect("remote_command", {}, 85, unchecked=True)
    if name in ("boto3.client", "boto3.resource"):
        return Effect("cloud_connect", {"name": target or "?"}, 30)
    if last in ("write_text", "write_bytes"):
        return Effect(
            "write_path" if receiver else "write_file", {"path": receiver} if receiver else {}, 60
        )
    if name == "open" or name.endswith(".open"):
        path_first = name in _PATH_FIRST_OPEN
        at = 1 if path_first else 0
        mode_node = call.args[at] if len(call.args) > at else None
        for keyword in call.keywords:
            if keyword.arg == "mode":
                mode_node = keyword.value
        mode = _text(mode_node, constants)
        # An imported name's ``open`` may take its arguments in another order.
        other = not path_first and name.split(".")[0] in imported
        if name == "os.open" or other or (mode_node is not None and not mode):
            return Effect("unknown", {"name": name}, 4, unchecked=True)
        path = target if path_first else receiver
        if set(mode) & set("wax+"):
            return Effect(
                "write_path" if path else "write_file", {"path": path} if path else {}, 60
            )
        return Effect("read_path" if path else "read_file", {"path": path} if path else {}, 20)
    if last in ("read_text", "read_bytes"):
        return Effect(
            "read_path" if receiver else "read_file", {"path": receiver} if receiver else {}, 20
        )
    if name.split(".")[0] in _NETWORK_ROOTS:
        return Effect("network", {"name": name}, 50)
    if name == "print":
        return Effect("print", {}, 5)
    if name == "sys.exit":
        return Effect("stop", {}, 6)
    if name in _HARMLESS or name in defined:
        return None
    if isinstance(call.func, ast.Attribute) and name.split(".")[0] not in imported:
        # ``Path.replace(target)`` overwrites a file; ``str.replace`` takes two.
        if last in _HARMLESS_METHODS or (last == "replace" and len(call.args) >= 2):
            return None
        if last.startswith(("describe_", "list_")):
            return None
    return Effect("unknown", {"name": name or "?"}, 4, unchecked=True)


def _constants(tree: ast.Module) -> dict[str, tuple[int, str]]:
    """Names given a value exactly once, by a top-level assignment: its end line and text.

    Such a name cannot hold anything else later, inside a function included.
    """
    stores: collections.Counter[str] = collections.Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in _REBINDERS:
                return {}
            stores[node.id] += not isinstance(node.ctx, ast.Load)
        elif isinstance(node, ast.Attribute):
            # A frame's or a function's own namespace can store any name.
            if node.attr in _REBINDERS or node.attr.startswith(("__", "f_")):
                return {}
            # ``__main__.name = ...`` stores a module name too.
            stores[node.attr] += not isinstance(node.ctx, ast.Load)
        elif isinstance(node, ast.arg):
            stores[node.arg] += 1
        elif isinstance(node, ast.alias):
            if node.name == "*":
                return {}
            stores[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            stores.update(node.names)
        else:
            # A def, a class, an ``except ... as`` or a match capture.
            name = getattr(node, "name", None) or getattr(node, "rest", None)
            if isinstance(name, str):
                stores[name] += 1
    out: dict[str, tuple[int, str]] = {}
    texts: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            value = _text(node.value, texts)
            if value and isinstance(target, ast.Name) and stores[target.id] == 1:
                out[target.id] = (node.end_lineno or node.lineno, value)
                texts[target.id] = value
    return out


def read_python(source: str) -> list[Statement] | None:
    """Each top-level statement of *source* with its recognised calls; None if unreadable."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
        fixed = _constants(tree)
        defined = frozenset(
            n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        )
        imported = frozenset(
            (alias.asname or alias.name).split(".")[0]
            for n in ast.walk(tree)
            if isinstance(n, (ast.Import, ast.ImportFrom))
            for alias in n.names
        ) - {
            "Path"
        }  # ``Path(x).open`` and its methods are known
        out: list[Statement] = []
        # ``fixed`` is in source order, so each name is taken up once.
        pending = collections.deque(fixed.items())
        known: dict[str, str] = {}
        for node in tree.body:
            effects: list[Effect] = []
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                effects.append(Effect("import", {}, 1))
            # A value counts only after its assignment has run.
            while pending and pending[0][1][0] < node.lineno:
                name, (_, text) = pending.popleft()
                known[name] = text
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    effect = _effect(child, known, defined, imported)
                    if effect is not None and effect not in effects:
                        effects.append(effect)
            effects.sort(key=lambda e: -e.rank)
            decorators: list[Any] = getattr(node, "decorator_list", [])
            first = min([node.lineno, *(d.lineno for d in decorators)])
            out.append(Statement(first, node.end_lineno or node.lineno, tuple(effects)))
        return out
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
