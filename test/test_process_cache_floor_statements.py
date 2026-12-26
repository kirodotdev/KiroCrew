"""What ``process_cache_floor_statements`` counts as a floor statement naming a cache."""

from __future__ import annotations

from pathlib import Path

import pytest
from process_cache_floor_statements import FloorStatements


def _src(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "kiro_crew"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_a_name_and_a_module_in_two_unrelated_statements_do_not_count(tmp_path) -> None:
    src = _src(tmp_path, {"lease.py": "_held = {}\n_x = {}\n", "status.py": "_held = {}\n"})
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

    assert statements.names("lease.py", "_x")
    assert statements.names("status.py", "_held")
    assert not statements.names("lease.py", "_held")


def test_each_entry_of_a_module_table_vouches_only_for_its_own_module(tmp_path) -> None:
    src = _src(tmp_path, {"a.py": "_x = {}\n_y = {}\n", "b.py": "_y = {}\n"})
    floor = "_TABLE = {'kiro_crew.a': ('_x',), 'kiro_crew.b': ('_y',)}\n"
    statements = FloorStatements([floor], src)

    assert statements.names("a.py", "_x")
    assert statements.names("b.py", "_y")
    assert not statements.names("a.py", "_y")


def test_a_package_prefix_joined_to_a_leaf_names_that_module(tmp_path) -> None:
    src = _src(tmp_path, {"pkg/__init__.py": "", "pkg/broker.py": "_BROKER = None\n"})
    floor = "\n".join(
        [
            "def _reset():",
            "    for leaf, name in (('broker', '_BROKER'),):",
            "        module = sys.modules.get('kiro_crew.pkg.' + leaf)",
            "        setattr(module, name, None)",
        ]
    )

    assert FloorStatements([floor], src).names("pkg/broker.py", "_BROKER")


def test_a_statement_about_a_submodule_does_not_vouch_for_its_package(tmp_path) -> None:
    src = _src(
        tmp_path,
        {"board/__init__.py": "_unbound = {}\n", "board/canvas.py": "_unbound = {}\n"},
    )
    floor = "\n".join(
        [
            "def _reset_canvas():",
            "    canvas = sys.modules.get('kiro_crew.board.canvas')",
            "    canvas._unbound.clear()",
        ]
    )
    statements = FloorStatements([floor], src)

    assert statements.names("board/canvas.py", "_unbound")
    assert not statements.names("board/__init__.py", "_unbound")


def test_a_write_through_a_mirror_facade_names_its_owner(tmp_path) -> None:
    src = _src(
        tmp_path,
        {
            "slice.py": "_PROBED = None\n",
            "sandbox.py": "import _facade_mirror\n_OWNERS = ('kiro_crew.slice',)\n",
        },
    )
    floor = "\n".join(
        [
            "def _pin(_floor_monkeypatch):",
            "    import kiro_crew.sandbox as sb",
            "    sb._PROBED = None",
        ]
    )

    assert FloorStatements([floor], src).names("slice.py", "_PROBED")


@pytest.mark.parametrize(
    "decorator",
    ["@pytest.fixture", "@pytest.fixture(autouse=True, scope='session')"],
)
def test_an_opt_in_or_session_fixture_is_not_read(tmp_path, decorator) -> None:
    src = _src(tmp_path, {"e.py": "_pool = None\n"})
    floor = "\n".join(
        [
            decorator,
            "def _pools():",
            "    yield",
            "    sys.modules.get('kiro_crew.e')._pool = None",
        ]
    )

    assert not FloorStatements([floor], src).names("e.py", "_pool")
