"""No adoption module names a shipped built-in (former built-in adoption, matrix row 20).

The pin table is data: the adoption machinery reads an app's name from it and never spells
one, so a new built-in or a deleted copy changes no adoption module. The one stated
exception is the row keys of ``legacy_state_moves.LEGACY_STATE_MOVES``
(app-kit-platform.md § 33, "A legacy state move holds the swap").
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins

_SRC = Path(kiro_crew.__file__).resolve().parent

_ADOPTION_MODULES = (
    "apps/builtin_adoption.py",
    "apps/builtin_adoption_apply.py",
    "apps/builtin_adoption_baseline.py",
    "apps/builtin_adoption_checks.py",
    "apps/builtin_adoption_fetch.py",
    "apps/builtin_adoption_markers.py",
    "apps/builtin_adoption_mcp.py",
    "apps/builtin_adoption_pins.py",
    "apps/builtin_adoption_state.py",
    "apps/manager_adopt.py",
    "apps/agent_config_writer.py",
    "apps/legacy_state_moves.py",
)

#: The one stated exception to "no adoption module names a built-in": the row keys of
#: ``legacy_state_moves.LEGACY_STATE_MOVES``. A row binds a move out of a layout core
#: itself created (so the move's code is core's) to the app it moves state for, and goes
#: with that move once no supported upgrade path can still hold the layout
#: (app-kit-platform.md § 33, "A legacy state move holds the swap"). A new row fails here
#: until it is listed with the same reason.
_STATED_NAME_EXCEPTIONS: dict[str, frozenset[str]] = {
    "apps/legacy_state_moves.py": frozenset({"auto-research", "md-notebook"}),
}


def _builtin_identifiers() -> set[str]:
    """Every built-in name and package dir, and every pinned name with its package spelling.

    The pinned names keep the census whole once a wheel copy is deleted and its pin row kept.
    """
    from kiro_crew.apps.builtins import BUILTIN_NAMES
    from kiro_crew.apps.execution import _shipped_builtin_apps

    names = set(BUILTIN_NAMES)
    for root, name in _shipped_builtin_apps():
        names |= {name, root.name}
    document = json.loads((_SRC / "apps" / "adoption-pins.json").read_text(encoding="utf-8"))
    for name in parse_adoption_pins(document):
        names |= {name, name.replace("-", "_")}
    return names


def _string_literals(source: str) -> set[str]:
    return {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


@pytest.mark.parametrize("rel", _ADOPTION_MODULES)
def test_no_adoption_module_names_a_shipped_built_in(rel):
    builtins = _builtin_identifiers()
    assert builtins, "the census found no shipped built-in"
    literals = _string_literals((_SRC / rel).read_text(encoding="utf-8"))
    assert sorted(literals & builtins) == sorted(_STATED_NAME_EXCEPTIONS.get(rel, ()))


def test_the_legacy_state_move_rows_are_the_stated_exception():
    """The live keys, not only the literals: a key spelled through a constant counts too."""
    from kiro_crew.apps.legacy_state_moves import LEGACY_STATE_MOVES

    assert set(LEGACY_STATE_MOVES) == _STATED_NAME_EXCEPTIONS["apps/legacy_state_moves.py"]
    assert set(LEGACY_STATE_MOVES) <= _builtin_identifiers()


def test_the_literal_scan_finds_a_planted_name():
    some = sorted(_builtin_identifiers())[0]
    assert some in _string_literals(f"X = {some!r}\n")
