"""Which owners of a facade a module imports, and which ones it borrows.

A borrower (``_facade_compose.borrow``) runs copies of some owner functions on its own names
before the facade is loaded. Every owner it imports has to be one it hands to ``borrow``: what
it takes from another stays the owner's own, and no patch through either module reaches it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable


def imported_owners(targets: Iterable[tuple[ast.AST, str]], owner_package: str) -> set[str]:
    """The owners among *targets*, the ``(node, dotted name)`` of each import of a module.

    An import of the package itself reaches every owner, and is named ``"*"``.
    """
    found = set()
    for node, target in targets:
        if target.startswith(f"{owner_package}."):
            found.add(target.removeprefix(f"{owner_package}.").partition(".")[0])
        elif target == owner_package and getattr(node, "module", "") != owner_package:
            found.add("*")
    return found


def borrowed_owners(source: str, owner_package: str) -> set[str]:
    """The owners a module hands to ``borrow(globals(), (...))``."""
    tree = ast.parse(source)
    imported = {
        alias.asname or alias.name: alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner_package
        for alias in node.names
    }
    return {
        imported[owner.id]
        for node in tree.body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "borrow"
        for owner in node.value.args[1].elts
    }
