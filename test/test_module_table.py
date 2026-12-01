"""``patched_sys_modules`` fakes module-table entries and never empties the table.

The table is ``sys.modules``. Emptying it, even for an instant, lets a thread that
imports in that instant register a second copy of a package; these tests pin that the
restore touches only the entries the block changed.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew
from kiro_crew.testing.module_table import load_private_copy, patched_sys_modules


class _Recording(dict):
    """A table that records every write, removal and ``clear``."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.written: list[str] = []
        self.removed: list[str] = []
        self.cleared = 0

    def __setitem__(self, key, value) -> None:
        self.written.append(key)
        super().__setitem__(key, value)

    def update(self, other=(), **kwargs) -> None:
        self.written.extend(dict(other, **kwargs))
        super().update(other, **kwargs)

    def __delitem__(self, key) -> None:
        self.removed.append(key)
        super().__delitem__(key)

    def pop(self, key, *default):
        if key in self:
            self.removed.append(key)
        return super().pop(key, *default)

    def clear(self) -> None:
        self.cleared += 1
        super().clear()


def _table() -> tuple[_Recording, dict]:
    kept, faked = types.ModuleType("kept"), types.ModuleType("faked")
    start = {"kept": kept, "faked": faked, "blocked": None}
    return _Recording(start), start


def test_the_block_sees_the_values_and_the_exit_puts_every_entry_back() -> None:
    table, start = _table()
    stand_in = types.ModuleType("stand_in")
    with patched_sys_modules({"faked": stand_in, "absent": None}, _table=table) as seen:
        assert seen is table
        assert table["faked"] is stand_in
        assert table["absent"] is None
        assert table["kept"] is start["kept"]
    assert dict(table) == start
    assert all(table[name] is module for name, module in start.items())


def test_what_the_block_added_removed_or_replaced_is_undone() -> None:
    table, start = _table()
    with patched_sys_modules(_table=table):
        table["first_import"] = types.ModuleType("first_import")
        del table["faked"]
        table["blocked"] = types.ModuleType("blocked")
    assert dict(table) == start
    assert table["faked"] is start["faked"]


def test_an_entry_the_block_left_alone_is_never_removed_or_rewritten() -> None:
    table, _ = _table()
    with patched_sys_modules({"faked": None, "absent": None}, _table=table):
        table["first_import"] = types.ModuleType("first_import")
    assert table.cleared == 0
    assert "kept" not in table.removed
    assert "kept" not in table.written
    assert sorted(table.removed) == ["absent", "first_import"]


def test_the_end_state_is_the_one_patch_dict_leaves() -> None:
    ours, start = _table()
    theirs = dict(start)
    values = {"faked": None, "absent": types.ModuleType("absent")}
    with patched_sys_modules(values, _table=ours), patch.dict(theirs, values):
        for table in (ours, theirs):
            table["first_import"] = None
            del table["kept"]
    assert dict(ours) == theirs == start


def test_one_instance_is_entered_in_turn_and_nested() -> None:
    table, start = _table()
    faking = patched_sys_modules({"faked": None}, _table=table)
    for _ in range(2):
        with faking:
            assert table["faked"] is None
            with faking:
                table["inner"] = None
            assert "inner" not in table
            assert table["faked"] is None
        assert dict(table) == start


def test_the_exit_restores_when_the_block_raises() -> None:
    table, start = _table()
    with pytest.raises(RuntimeError):
        with patched_sys_modules({"faked": None}, _table=table):
            raise RuntimeError("boom")
    assert dict(table) == start


def test_the_default_table_is_sys_modules_and_the_package_stays_bound() -> None:
    name = "module_table_probe_that_is_not_installed"
    with patched_sys_modules({name: None}):
        assert sys.modules[name] is None
        with pytest.raises(ImportError):
            __import__(name)
        assert sys.modules["kiro_crew"] is kiro_crew
    assert name not in sys.modules
    assert sys.modules["kiro_crew"] is kiro_crew


def _package_table() -> tuple[dict, types.ModuleType, types.ModuleType]:
    package, child = types.ModuleType("pkg"), types.ModuleType("pkg.child")
    package.child = child
    return {"pkg": package, "pkg.child": child}, package, child


def test_a_module_first_imported_in_the_block_leaves_its_package_too() -> None:
    """An import binds the module on its parent; the exit takes both away.

    A binding left behind would hand ``from pkg import fresh`` a module the table
    does not hold, while ``import pkg.fresh`` builds a second one.
    """
    table, package, _ = _package_table()
    with patched_sys_modules(_table=table):
        fresh = types.ModuleType("pkg.fresh")
        table["pkg.fresh"] = fresh
        package.fresh = fresh
    assert "pkg.fresh" not in table
    assert not hasattr(package, "fresh")


def test_a_child_imported_again_in_the_block_is_bound_back_on_its_package() -> None:
    table, package, child = _package_table()
    with patched_sys_modules(_table=table):
        again = types.ModuleType("pkg.child")
        table["pkg.child"] = again
        package.child = again
    assert table["pkg.child"] is child
    assert package.child is child


def test_a_package_attribute_the_import_did_not_bind_is_left_alone() -> None:
    """A facade name that shadows its submodule on purpose is not the import's."""
    table, package, _ = _package_table()
    export = object()
    package.child = export
    with patched_sys_modules({"pkg.blocked": None}, _table=table):
        table["pkg.child"] = types.ModuleType("pkg.child")
        table["pkg.other"] = types.ModuleType("pkg.other")
        package.blocked = "set by the test"
    assert package.child is export
    assert package.blocked == "set by the test"


def test_a_real_import_in_the_block_leaves_no_binding_on_its_package(tmp_path, monkeypatch) -> None:
    root = "module_table_binding_probe"
    (tmp_path / root).mkdir()
    (tmp_path / root / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / root / "child.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location(
        root, tmp_path / root / "__init__.py", submodule_search_locations=[str(tmp_path / root)]
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, root, package)
    spec.loader.exec_module(package)

    with patched_sys_modules():
        child = importlib.import_module(f"{root}.child")
        assert package.child is child
    assert f"{root}.child" not in sys.modules
    assert not hasattr(package, "child")


def test_a_private_copy_lives_inside_the_package_and_leaves_the_shared_module() -> None:
    import kiro_crew.tunnel as shared

    with pytest.MonkeyPatch.context() as patched:
        copy = load_private_copy("kiro_crew.tunnel", "_module_table_copy_probe", patched)
        assert copy.__name__ == "kiro_crew.tunnel._module_table_copy_probe"
        assert sys.modules["kiro_crew.tunnel._module_table_copy_probe"] is copy
        assert copy is not shared
        assert copy.__file__ == shared.__file__
    assert "kiro_crew.tunnel._module_table_copy_probe" not in sys.modules
    assert sys.modules["kiro_crew.tunnel"] is shared
    assert not hasattr(shared, "_module_table_copy_probe")


def test_a_private_copy_of_a_package_init_lives_inside_that_package(monkeypatch) -> None:
    copy = load_private_copy("kiro_crew", "_module_table_init_probe", monkeypatch)
    assert copy.__name__ == "kiro_crew._module_table_init_probe"
    assert copy.__file__ == kiro_crew.__file__
    assert copy is not kiro_crew and not hasattr(kiro_crew, "_module_table_init_probe")


def test_a_private_copy_name_is_one_name_inside_the_package(monkeypatch) -> None:
    with pytest.raises(ValueError):
        load_private_copy("kiro_crew.tunnel", "elsewhere.copy", monkeypatch)


_HAND_ROLLED_COPY = re.compile(r"find_spec\(\s*[\"']kiro_crew\.")


def _hand_rolls_a_package_copy(text: str) -> bool:
    """A test that locates a ``kiro_crew`` module and loads it again by path itself.

    shortcut: a text match on a literal ``find_spec("kiro_crew.<mod>")``. A copy
    located through a module's ``__file__`` is :func:`_copies_through_file`'s.
    """
    return "spec_from_file_location" in text and _HAND_ROLLED_COPY.search(text) is not None


def _kiro_crew_module_names(tree: ast.Module) -> set[str]:
    """The names a source binds by importing from ``kiro_crew``, at any depth."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "kiro_crew":
                    names.add(alias.asname or "kiro_crew")
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            if node.module.split(".")[0] == "kiro_crew":
                names |= {alias.asname or alias.name for alias in node.names}
    return names


def _names_a_package_module(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("kiro_crew.")
    )


def _copies_through_file(text: str) -> bool:
    """A ``spec_from_file_location`` on an imported ``kiro_crew`` module's ``__file__``.

    The copy is a finding unless its name is a literal inside the package.
    shortcut: a location built from a path (``Path(__file__).parent / "routes.py"``)
    is not seen; it would need the path resolved to tell a module from a script.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    imported = _kiro_crew_module_names(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, (ast.Attribute, ast.Name))):
            continue
        callee = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
        if callee != "spec_from_file_location":
            continue
        keywords = {k.arg: k.value for k in node.keywords}
        name = node.args[0] if node.args else keywords.get("name")
        location = node.args[1] if len(node.args) > 1 else keywords.get("location")
        if location is None or _names_a_package_module(name):
            continue
        for sub in ast.walk(location):
            if isinstance(sub, ast.Attribute) and sub.attr == "__file__":
                root = sub.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name) and root.id in imported:
                    return True
    return False


def test_the_copy_detector_sees_a_hand_rolled_copy() -> None:
    hand_rolled = (
        'found = importlib.util.find_spec("kiro_crew.flock_compat")\n'
        'spec = importlib.util.spec_from_file_location("_copy", found.origin)\n'
    )
    assert _hand_rolls_a_package_copy(hand_rolled)
    assert not _hand_rolls_a_package_copy(
        'load_private_copy("kiro_crew.flock_compat", "_copy", monkeypatch)\n'
    )
    # Locating the package root for a child's PYTHONPATH copies no module.
    assert not _hand_rolls_a_package_copy(
        'spec = importlib.util.find_spec("kiro_crew")\n# spec_from_file_location\n'
    )


@pytest.mark.parametrize(
    "source",
    [
        "import kiro_crew.learn as learn_mod\n"
        "spec = importlib.util.spec_from_file_location('_probe', learn_mod.__file__)\n",
        "def test_x():\n    from kiro_crew.metrics import crew_log_health as health\n"
        "    spec = importlib.util.spec_from_file_location('_probe', str(health.__file__))\n",
        "import kiro_crew\n"
        "spec = spec_from_file_location(name='_probe', location=kiro_crew.__file__)\n",
        "import kiro_crew.dashboard.routes.chat\n"
        "spec = spec_from_file_location('_probe', kiro_crew.dashboard.routes.chat.__file__)\n",
    ],
)
def test_the_copy_detector_sees_a_copy_located_through_a_module_file(source: str) -> None:
    assert _copies_through_file(source)


@pytest.mark.parametrize(
    "source",
    [
        # Named inside the package already, or through the helper.
        "import kiro_crew.learn as learn_mod\n"
        "spec = spec_from_file_location('kiro_crew._probe', learn_mod.__file__)\n",
        "from kiro_crew import learn\nload_private_copy(learn.__name__, '_probe', monkeypatch)\n",
        # A script, or a file next to an imported module that is not that module.
        "spec = spec_from_file_location('_gate', _REPO / 'scripts' / 'gate.py')\n",
        "import os\nspec = spec_from_file_location('_probe', os.__file__)\n",
        "from kiro_crew.testing.wait import await_until\n"
        "spec = spec_from_file_location('_probe', Path(__file__).parent / 'x.py')\n",
    ],
)
def test_the_copy_detector_leaves_other_loads_alone(source: str) -> None:
    assert not _copies_through_file(source)


def _is_test_source(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_")


@pytest.mark.xdist_group(name="tree_scan_test_module_table")
def test_every_private_copy_of_a_package_module_goes_through_the_helper() -> None:
    """A copy named outside ``kiro_crew`` goes unmeasured on a cold xdist worker."""
    from source_corpus import iter_candidate_sources

    tests_root = Path(__file__).resolve().parent
    offenders = []
    for path in sorted(tests_root.rglob("*.py")):
        if path.resolve() == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if _hand_rolls_a_package_copy(text) or (
            "spec_from_file_location" in text and _copies_through_file(text)
        ):
            offenders.append(path)
    offenders += [
        path
        for path, text in iter_candidate_sources(
            require_all=("spec_from_file_location",), require_any=("find_spec", "__file__")
        )
        if _hand_rolls_a_package_copy(text)
        or (_is_test_source(path) and _copies_through_file(text))
    ]
    assert not offenders, (
        "load a private copy of a kiro_crew module with "
        f"kiro_crew.testing.module_table.load_private_copy: {offenders}"
    )
