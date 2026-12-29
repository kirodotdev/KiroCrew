"""The K5 sys-modules-eviction detector of ``test_flake_pattern_ratchet.py``.

An eviction from ``sys.modules`` changes the module graph that every later test on
the worker imports from, so the scope that makes it also undoes it (D11). Two shapes
are counted:

* ``del sys.modules[...]`` or ``sys.modules.pop(...)`` with no restore in the same
  function.
* Any eviction, ``monkeypatch.delitem(sys.modules, ...)`` included, that a later line
  of the same function imports again under the same name, in a function that never
  puts the parent package's attribute back. The import binds the fresh copy on the
  package, so restoring the ``sys.modules`` entry alone leaves ``from pkg import mod``
  and every ``monkeypatch.setattr("pkg.mod.name", ...)`` on a copy no other module
  imported. Load a private copy with ``kiro_crew.testing.module_table.load_private_copy``
  instead.

``importlib.reload`` is ``kirocrew.test-in-process-reload``'s, not this. Known miss:
an import that the code under test makes, rather than the test function itself. The
detector takes the ratchet's parsed module (``calls``, ``writes``,
``enclosing_function``); the ratchet owns counting and runs the cases kept here.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

#: Calls that put a package attribute back, or record it for monkeypatch to.
_PARENT_RESTORES = frozenset({"setattr", "delattr", "patch"})


def _dotted(node: ast.AST) -> str:
    """``a.b.c`` for a Name/Attribute chain, else ''."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _restores_sys_modules(fn: ast.AST) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and _dotted(target.value) == "sys.modules":
                    return True
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name.endswith("patched_sys_modules"):
                return True
            if name.endswith(("setitem", "patch.dict", "delitem")) and node.args:
                if _dotted(node.args[0]) == "sys.modules":
                    return True
    return False


def _module_named(node: ast.AST | None) -> str | None:
    """The module a string literal names, or ``$name`` for one bare variable."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return f"${node.id}"
    return None


def _eviction(node: ast.AST) -> tuple[bool, str | None] | None:
    """``(the entry comes back through monkeypatch, the module evicted)``, else None."""
    if isinstance(node, ast.Delete):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and _dotted(target.value) == "sys.modules":
                return False, _module_named(target.slice)
        return None
    if not isinstance(node, ast.Call):
        return None
    callee = _dotted(node.func)
    if callee == "sys.modules.pop":
        return False, _module_named(node.args[0]) if node.args else None
    if callee.endswith(".delitem") and len(node.args) >= 2:
        if _dotted(node.args[0]) == "sys.modules":
            return True, _module_named(node.args[1])
    return None


def _imported_again(fn: ast.AST, name: str, after: int) -> bool:
    """Whether a line of *fn* after line *after* imports *name* by that name."""
    for node in ast.walk(fn):
        if getattr(node, "lineno", 0) <= after:
            continue
        if isinstance(node, ast.Import):
            if any(alias.name == name for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if not node.level and node.module == name:
                return True
        elif isinstance(node, ast.Call) and node.args:
            callee = _dotted(node.func)
            if callee == "__import__" or callee.endswith("import_module"):
                if _module_named(node.args[0]) == name:
                    return True
    return False


def _puts_the_parent_back(fn: ast.AST, name: str) -> bool:
    """Whether *fn* restores the attribute an import of *name* binds on its package.

    For a module held in a variable any such call counts, since the leaf it names
    cannot be read off the source.
    """
    literal = None if name.startswith("$") else name
    leaf = literal.rpartition(".")[2] if literal else None
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            if _dotted(node.func).rpartition(".")[2] not in _PARENT_RESTORES or not node.args:
                continue
            if literal is None:
                return True
            first = node.args[0]
            if isinstance(first, ast.Constant) and first.value == literal:
                return True
            second = node.args[1] if len(node.args) > 1 else None
            if isinstance(second, ast.Constant) and second.value == leaf:
                return True
        elif isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Attribute) and (literal is None or target.attr == leaf)
                for target in node.targets
            ):
                return True
    return False


def k5_sys_modules_eviction(module) -> Iterable[ast.AST]:
    """Each eviction that can leave the module graph changed after the test."""
    for node in [*module.calls, *module.writes]:
        found = _eviction(node)
        if found is None:
            continue
        through_monkeypatch, name = found
        fn = module.enclosing_function(node)
        if not through_monkeypatch and (fn is None or not _restores_sys_modules(fn)):
            yield node
        elif (
            fn is not None
            and name is not None
            and _imported_again(fn, name, node.lineno)
            and not _puts_the_parent_back(fn, name)
        ):
            yield node


K5_CASES: tuple[tuple[str, ...], str] = (
    (
        "import sys\ndef test_x():\n    del sys.modules['m']\n",
        "import sys\ndef test_x():\n    sys.modules.pop('m', None)\n",
        "import importlib\nimport sys\ndef test_x(monkeypatch):\n"
        "    monkeypatch.delitem(sys.modules, 'pkg.m')\n    importlib.import_module('pkg.m')\n",
        "import sys\ndef test_x(monkeypatch):\n"
        "    monkeypatch.delitem(sys.modules, 'pkg.m', raising=False)\n"
        "    from pkg.m import thing\n",
        "import importlib\nimport sys\ndef test_x(monkeypatch, name):\n"
        "    monkeypatch.delitem(sys.modules, name)\n    importlib.import_module(name)\n",
        "import importlib\nimport sys\ndef test_x():\n    saved = sys.modules.pop('pkg.m')\n"
        "    try:\n        importlib.import_module('pkg.m')\n"
        "    finally:\n        sys.modules['pkg.m'] = saved\n",
    ),
    # A restore in the same function, and the reload the reload rule refuses. An
    # eviction imported again with its package attribute put back (setattr, delattr,
    # patch), one never imported again, one imported only before it, a different
    # module imported after it, and a private copy that evicts nothing.
    "import importlib\nimport sys\ndef test_x(monkeypatch):\n    del sys.modules['m']\n"
    "    sys.modules['m'] = saved\ndef test_y():\n    importlib.reload(mod)\n"
    "def test_z():\n    with patched_sys_modules():\n        del sys.modules['m']\n"
    "def test_p(monkeypatch):\n    monkeypatch.setattr(pkg, 'm', held)\n"
    "    monkeypatch.delitem(sys.modules, 'pkg.m')\n    importlib.import_module('pkg.m')\n"
    "def test_d(monkeypatch):\n    monkeypatch.delitem(sys.modules, 'pkg.m')\n"
    "    monkeypatch.delattr(pkg, 'm', raising=False)\n    run_the_code_that_imports_it()\n"
    "    assert importlib.import_module('pkg.m')\n"
    "def test_t():\n    with patched_sys_modules(), patch('pkg.m', held):\n"
    "        sys.modules.pop('pkg.m', None)\n        importlib.import_module('pkg.m')\n"
    "def test_q(monkeypatch):\n    monkeypatch.delitem(sys.modules, 'pkg.m', raising=False)\n"
    "    assert hoist() == []\n"
    "def test_r(monkeypatch):\n    importlib.import_module('pkg.m')\n"
    "    monkeypatch.delitem(sys.modules, 'pkg.m')\n"
    "def test_s(monkeypatch):\n    monkeypatch.delitem(sys.modules, 'pkg.m')\n"
    "    importlib.import_module('pkg.other')\n"
    "def test_c(monkeypatch):\n    spec = importlib.util.spec_from_file_location('_probe', path)\n"
    "    copy = importlib.util.module_from_spec(spec)\n"
    "    monkeypatch.setitem(sys.modules, '_probe', copy)\n    spec.loader.exec_module(copy)\n",
)
