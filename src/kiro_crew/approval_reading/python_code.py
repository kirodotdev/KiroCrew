"""The delete, write, network, cloud and program-start calls of Python source.

Read with :mod:`ast` only; nothing is imported or run. A statement with none of them
is reported as not recognised, never as harmless.
"""

from __future__ import annotations

import ast
import warnings
from typing import Any, NamedTuple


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
    if isinstance(node, ast.Call) and _name(node.func).split(".")[-1] == "Path" and node.args:
        return _text(node.args[0], constants)
    return ""


def _effect(call: ast.Call, constants: dict[str, str]) -> Effect | None:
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
        mode_node = call.args[1] if len(call.args) > 1 else None
        for keyword in call.keywords:
            if keyword.arg == "mode":
                mode_node = keyword.value
        mode = _text(mode_node, constants)
        path = target if name == "open" else receiver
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
    return None


def read_python(source: str) -> list[Statement] | None:
    """Each top-level statement of *source* with its recognised calls; None if unreadable."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
        constants: dict[str, str] = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                value = _text(node.value, constants)
                if isinstance(target, ast.Name) and value:
                    constants[target.id] = value
        out: list[Statement] = []
        for node in tree.body:
            effects: list[Effect] = []
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                effects.append(Effect("import", {}, 1))
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    effect = _effect(child, constants)
                    if effect is not None and effect not in effects:
                        effects.append(effect)
            effects.sort(key=lambda e: -e.rank)
            decorators: list[Any] = getattr(node, "decorator_list", [])
            first = min([node.lineno, *(d.lineno for d in decorators)])
            out.append(Statement(first, node.end_lineno or node.lineno, tuple(effects)))
        return out
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
