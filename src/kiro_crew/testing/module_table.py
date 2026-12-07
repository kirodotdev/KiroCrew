"""Fake ``sys.modules`` entries for a block without ever emptying the table.

``mock.patch.dict(sys.modules, ...)`` restores on exit with ``clear()`` followed by
``update(original)``. Between the two calls the table is empty, and a thread that
imports ``kiro_crew.something`` in that gap starts loading a second ``kiro_crew``
package; when it registers the package after the refill, ``sys.modules["kiro_crew"]``
is that new object, which has none of the submodule attributes the already-imported
modules were bound under. Every later ``monkeypatch.setattr("kiro_crew.mod.name", ...)``
on that worker then fails with ``AttributeError``.

:func:`patched_sys_modules` gives a block the same view ``patch.dict`` gives it and
restores key by key: an entry the block added is removed, an entry it changed or
removed is put back, and every other entry stays in the table throughout.

An import ends by binding the module on its parent package, so the exit undoes that
binding with the entry: a module first imported in the block leaves its package too,
and a package whose child the block imported again points back at the child it had.
Otherwise ``from kiro_crew import mod`` and a ``monkeypatch.setattr("kiro_crew.mod.x",
...)`` would reach a module the table does not hold, while ``import kiro_crew.mod``
builds another one.

:func:`load_private_copy` runs a module's source fresh in a module only the test
holds, for a test that must see an import run again (a missing dependency, a
declared default) without evicting or reloading the shared module.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Mapping, MutableMapping
from types import ModuleType, TracebackType
from typing import Any, Protocol

__all__ = ["load_private_copy", "patched_sys_modules"]

_ABSENT: Any = object()


class _ItemSetter(Protocol):
    """What :func:`load_private_copy` needs of ``pytest.MonkeyPatch``."""

    def setitem(self, dic: Any, name: Any, value: Any) -> None: ...


def load_private_copy(module_name: str, copy_name: str, patcher: _ItemSetter) -> ModuleType:
    """Run *module_name*'s source in a new module named ``<its package>.<copy_name>``.

    The copy is registered in ``sys.modules`` through *patcher* before its body runs
    (``dataclasses`` and ``from __future__ import annotations`` read it there) and
    is never bound on the package, so the shared module and every name imported from
    it stay as they were. It lives inside the package because coverage measured by
    package (``--cov=kiro_crew``) judges a module by its ``__name__``: a copy named
    outside the package goes unmeasured on any worker that had not traced the file
    already, and the branch only the copy runs reads as uncovered.

    A package's own ``__init__`` is copied into the package itself
    (``kiro_crew.<copy_name>`` for ``kiro_crew``), so its relative imports still
    resolve against that package.
    """
    if "." in copy_name:
        raise ValueError(f"copy_name is one name inside the package, not {copy_name!r}")
    found = importlib.util.find_spec(module_name)
    if found is None or found.origin is None:
        raise ModuleNotFoundError(f"no source file for {module_name}")
    is_package = found.submodule_search_locations is not None
    package = module_name if is_package else module_name.rpartition(".")[0]
    private_name = f"{package}.{copy_name}" if package else copy_name
    spec = importlib.util.spec_from_file_location(private_name, found.origin)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {found.origin} as {private_name}")
    module = importlib.util.module_from_spec(spec)
    patcher.setitem(sys.modules, private_name, module)
    spec.loader.exec_module(module)
    return module


class patched_sys_modules:  # noqa: N801 - used as a function, like ``patch.dict``
    """Context manager: ``sys.modules`` with *values* set, restored key by key on exit.

    ``patched_sys_modules({"pip": None})`` makes ``import pip`` fail inside the block;
    ``patched_sys_modules()`` only restores. On exit the table holds exactly what it
    held on entry, as after ``patch.dict``: a module first imported inside the block
    is removed again. One instance may be entered more than once, nested or in turn.
    """

    def __init__(
        self,
        values: Mapping[str, Any] | None = None,
        *,
        _table: MutableMapping[str, Any] | None = None,
    ) -> None:
        self._values = dict(values or {})
        self._table = sys.modules if _table is None else _table
        self._entered: list[dict[str, Any]] = []

    def __enter__(self) -> MutableMapping[str, Any]:
        self._entered.append(dict(self._table))
        self._table.update(self._values)
        return self._table

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        table = self._table
        before = self._entered.pop()
        dropped = {name: table.pop(name, None) for name in list(table) if name not in before}
        displaced: dict[str, Any] = {}
        for name, module in before.items():
            current = table.get(name, _ABSENT)
            if current is not module:
                displaced[name] = current
                table[name] = module
        for name, module in dropped.items():
            _rebind_parent(table, name, module, _ABSENT)
        for name, module in displaced.items():
            _rebind_parent(table, name, module, before[name])


def _rebind_parent(table: MutableMapping[str, Any], name: str, left: Any, original: Any) -> None:
    """Point *name*'s parent package back at *original* where the block bound *left*.

    Only a binding to the very object the block left in the table is touched: a
    package attribute that names anything else (a facade's export shadowing a
    submodule, a stand-in the test set) is not the import's, so it stays.
    """
    parent_name, _, child = name.rpartition(".")
    namespace = getattr(table.get(parent_name), "__dict__", None) if parent_name else None
    if left is None or left is _ABSENT or not isinstance(namespace, dict):
        return
    if namespace.get(child, _ABSENT) is not left:
        return
    if original is _ABSENT or original is None:
        del namespace[child]
    else:
        namespace[child] = original
