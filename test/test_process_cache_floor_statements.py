"""What ``process_cache_floor_statements`` counts as a floor reset of a module cache."""

from __future__ import annotations

from pathlib import Path

from process_cache_floor_statements import FloorStatements


def _src(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "kiro_crew"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_a_name_and_a_module_in_two_unrelated_statements_are_not_a_reset(tmp_path) -> None:
    src = _src(tmp_path, {"lease.py": "_held = {}\n_x = {}\n"})
    floor = "\n".join(
        [
            "def _reset_lease():",
            "    module = sys.modules.get('kiro_crew.lease')",
            "    module._x.clear()",
            "",
            "def _other():",
            "    '''Mentions lease and _held, about another module.'''",
            "    status = sys.modules.get('kiro_crew.status')",
            "    status._held.clear()",
        ]
    )
    statements = FloorStatements([floor], src)

    assert statements.resets("lease.py", "_x")
    assert not statements.resets("lease.py", "_held")


def test_each_entry_of_a_module_table_vouches_only_for_its_own_module(tmp_path) -> None:
    src = _src(tmp_path, {"a.py": "_x = {}\n_y = {}\n", "b.py": "_y = {}\n"})
    floor = "_TABLE = {'kiro_crew.a': ('_x',), 'kiro_crew.b': ('_y',)}\n"
    statements = FloorStatements([floor], src)

    assert statements.resets("a.py", "_x")
    assert statements.resets("b.py", "_y")
    assert not statements.resets("a.py", "_y")


def test_a_package_prefix_joined_to_a_leaf_names_that_module(tmp_path) -> None:
    src = _src(tmp_path, {"pkg/broker.py": "_BROKER = None\n"})
    floor = "\n".join(
        [
            "def _reset():",
            "    for leaf, name in (('broker', '_BROKER'),):",
            "        module = sys.modules.get('kiro_crew.pkg.' + leaf)",
            "        setattr(module, name, None)",
        ]
    )

    assert FloorStatements([floor], src).resets("pkg/broker.py", "_BROKER")


def test_a_reset_named_helper_of_the_module_counts_and_another_call_does_not(tmp_path) -> None:
    src = _src(
        tmp_path,
        {
            "c.py": "\n".join(
                [
                    "_z = None",
                    "_w = None",
                    "def reset_for_tests():",
                    "    global _z",
                    "    _z = None",
                    "def get():",
                    "    return _w",
                ]
            )
        },
    )
    floor = "\n".join(
        [
            "def _reset_c():",
            "    module = sys.modules.get('kiro_crew.c')",
            "    module.reset_for_tests()",
            "    module.get()",
        ]
    )
    statements = FloorStatements([floor], src)

    assert statements.resets("c.py", "_z")
    assert not statements.resets("c.py", "_w")


def test_a_reset_through_a_mirror_facade_reaches_its_owner(tmp_path) -> None:
    src = _src(
        tmp_path,
        {
            "shared.py": "_embedder = None\n",
            "facade.py": "import kiro_crew._facade_mirror\n_OWNERS = ('kiro_crew.shared',)\n",
        },
    )
    floor = "\n".join(
        [
            "def _drop():",
            "    module = sys.modules.get('kiro_crew.facade')",
            "    module._embedder = None",
        ]
    )

    assert FloorStatements([floor], src).resets("shared.py", "_embedder")
