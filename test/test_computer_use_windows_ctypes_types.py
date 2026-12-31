"""The Windows program-file modules define each ctypes type once, at module level.

ctypes keeps every pointer type and function prototype it makes in a process-wide cache,
keyed by the type it was made from. A ``Structure`` or ``Union`` defined inside a function
is a new type on every call, so a pointer or prototype made from it adds one more cache
entry per call, kept alive for as long as the gateway runs. A pointer to a module-level
type, or a prototype of module-level types, is made once and then found in that cache.

A class's base is judged by what it names in the module, not by how it is spelled, so an
alias (``from ctypes import Structure as S``) or a type from another module
(``wintypes.RECT``) counts. A base this cannot resolve from the module, such as a name
bound inside the function, counts too. This reads the source and the module's own
names, so it runs on every platform.
"""

from __future__ import annotations

import ast
import builtins
import ctypes
import inspect
import textwrap
from ctypes import wintypes
from types import ModuleType
from typing import Mapping

import pytest

from kiro_crew.computer_use import (
    app_identity,
    apps_windows,
    backend,
    launch_windows,
    policy,
    service,
    tools,
    types,
    windows_driver,
    windows_ffi,
    windows_ffi_com,
    windows_ffi_window,
    windows_foreground,
    windows_program_identity,
    windows_rights_by_open,
)
from kiro_crew.testing import fake_computer_use

#: The modules that read a Windows program file or its folders, and the ones around them.
MODULES: tuple[ModuleType, ...] = (
    app_identity,
    apps_windows,
    backend,
    launch_windows,
    policy,
    service,
    tools,
    types,
    windows_driver,
    windows_ffi,
    windows_ffi_com,
    windows_ffi_window,
    windows_foreground,
    windows_program_identity,
    windows_rights_by_open,
    fake_computer_use,
)

#: What :func:`_resolve` answers for a base it cannot look up in the module.
_UNRESOLVED = object()


def _is_ctypes_type(value: object) -> bool:
    """Whether *value* is a ctypes data or function type, by its ctypes metaclass."""
    return isinstance(value, type) and any(
        meta.__module__ == "_ctypes" for meta in type(value).__mro__
    )


def _resolve(node: ast.expr, namespace: Mapping[str, object]) -> object:
    """The object a base expression names in *namespace*, or :data:`_UNRESOLVED`."""
    if isinstance(node, ast.Name):
        if node.id in namespace:
            return namespace[node.id]
        return getattr(builtins, node.id, _UNRESOLVED)
    if isinstance(node, ast.Attribute):
        owner = _resolve(node.value, namespace)
        return _UNRESOLVED if owner is _UNRESOLVED else getattr(owner, node.attr, _UNRESOLVED)
    if isinstance(node, ast.Subscript):
        return _resolve(node.value, namespace)
    return _UNRESOLVED


def _root_name(node: ast.expr) -> str:
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def _bound_names(function: ast.AST) -> "set[str]":
    """Every name *function* binds in its body or its arguments, nested scopes included."""
    names: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add((node.asname or node.name).split(".", 1)[0])
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif node is not function and isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            names.add(node.name)
    return names


def _may_be_ctypes_type(base: ast.expr, namespace: Mapping[str, object], local: "set[str]") -> bool:
    if _root_name(base) in local:
        return True
    value = _resolve(base, namespace)
    return value is _UNRESOLVED or _is_ctypes_type(value)


def types_made_inside_functions(source: str, namespace: Mapping[str, object]) -> list[str]:
    """``line: what`` for each ctypes type *source* defines inside a function body.

    *namespace* is the module's own names, which a base is looked up in. Two shapes: a
    class with a base that is, or may be, a ctypes type (:func:`_may_be_ctypes_type`),
    and a three-argument ``type()`` call, which is the same definition written as a call.
    """
    found: list[str] = []

    def visit(node: ast.AST, function: "str | None", local: "set[str]") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                name = child.name if not isinstance(child, ast.Lambda) else "<lambda>"
                visit(child, name, local | _bound_names(child))
                continue
            if function is not None:
                if isinstance(child, ast.ClassDef) and any(
                    _may_be_ctypes_type(base, namespace, local) for base in child.bases
                ):
                    found.append(f"{child.lineno}: class {child.name} in {function}")
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "type"
                    and len(child.args) == 3
                ):
                    found.append(f"{child.lineno}: type() in {function}")
            visit(child, function, local)

    visit(ast.parse(source), None, set())
    return found


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_no_ctypes_type_is_defined_inside_a_function(module: ModuleType) -> None:
    assert types_made_inside_functions(inspect.getsource(module), vars(module)) == []


class _NotACtypesType(ValueError):
    """A module-level class that is no ctypes type, for the reader to leave alone."""


def test_the_reader_finds_a_type_defined_inside_a_function() -> None:
    source = textwrap.dedent("""
        import ctypes
        from ctypes import Structure as S
        from ctypes import wintypes

        class AtModuleLevel(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32)]

        def check(base):
            class Mapping(ctypes.Structure):
                _fields_ = [("a", ctypes.c_uint32)]

            class Aliased(S):
                pass

            class Rect(wintypes.RECT):
                pass

            class Handle(ctypes.c_void_p):
                pass

            class Given(base):
                pass

            Local = ctypes.Union

            class Hidden(Local):
                pass

            class Made(make_base()):
                pass

            class Plain(Error):
                pass

            class Bare:
                pass

            Twin = type("Twin", (ctypes.Union,), {"_fields_": []})
            return ctypes.POINTER(Mapping), ctypes.POINTER(AtModuleLevel), Twin

        def shadow():
            Error = ctypes.Structure

            class Shadowed(Error):
                pass

            return Shadowed
        """)
    namespace = {
        "ctypes": ctypes,
        "S": ctypes.Structure,
        "wintypes": wintypes,
        "Error": _NotACtypesType,
    }
    assert types_made_inside_functions(source, namespace) == [
        "10: class Mapping in check",
        "13: class Aliased in check",
        "16: class Rect in check",
        "19: class Handle in check",
        "22: class Given in check",
        "27: class Hidden in check",
        "30: class Made in check",
        "39: type() in check",
        "45: class Shadowed in shadow",
    ]
