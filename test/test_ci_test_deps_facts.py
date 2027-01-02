"""What one source defines and uses (`scripts/ci_test_deps_facts.py`).

Test selection compares two versions of a file with this. A digest that stays the same
hides a change from it; one that changes with a comment selects tests for nothing.
"""

from __future__ import annotations

import pytest

from scripts import ci_test_deps_facts as facts

SOURCE = '''
"""A module."""
import json
from . import near
from .near import thing as other

LIMIT = 3
TABLE = {"LIMIT": "first"}
LIMIT, (REST, *MORE) = 1, (2, 3)

if LIMIT:
    FLAG = near.flag
else:
    FLAG = None


@near.wrap(size=LIMIT)
def outer(value=LIMIT):
    def inner():
        return value

    class Local:
        def method(self):
            return LIMIT

    return [inner() for _ in range(other)]


class Shape(near.Base):
    sides = LIMIT

    @property
    def area(self):
        return getattr(self, "width") * json.loads
'''


def test_a_source_is_split_into_functions_and_names() -> None:
    found = facts.read(SOURCE)
    assert set(found.functions) == {
        "outer",
        "outer.<locals>.inner",
        "outer.<locals>.Local.method",
        "Shape.area",
    }
    assert set(found.symbols) == {
        *("json", "near", "other", "LIMIT", "TABLE", "REST", "MORE", "FLAG", facts.FLOW),
        *("outer", "Shape", "Shape.sides", "Shape.area"),
    }
    # A variable counts when the file binds it, an attribute or a keyword always.
    assert found.symbol_uses["outer"] == {"near", ".wrap", ".size", "LIMIT"}
    assert found.function_uses["outer"] == {"other"}
    assert found.function_uses["outer.<locals>.Local.method"] == {"LIMIT"}
    # A string that could be a name counts as an attribute; what the library has does not.
    assert found.function_uses["Shape.area"] == {".width", "json"}
    # Unless it stands in a table of plain data, which refers to nothing by itself.
    assert found.symbol_uses["TABLE"] == {"TABLE"}
    assert facts.FLOW in found.symbols and found.symbol_uses[facts.FLOW] == {"LIMIT"}


def test_imports_are_found_where_they_are_written() -> None:
    found = facts.read(
        "import kiro_crew.a.b\n"
        "from kiro_crew import c as d\n"
        "NAME = load('kiro_crew.e.run')\n"
        "def use():\n"
        "    from ..up import one\n"
    )
    assert set(found.imports) == {
        facts.Import("kiro_crew", "", 0, "kiro_crew", False),
        facts.Import("kiro_crew.a", "", 0, "kiro_crew", False),
        facts.Import("kiro_crew.a.b", "", 0, "kiro_crew", False),
        facts.Import("kiro_crew", "c", 0, "d", False),
        facts.Import("kiro_crew.e", "run", 0, "NAME", False),
        facts.Import("up", "one", 2, "use", True),
    }
    path = "src/kiro_crew/pack/mod.py"
    assert facts.module_name(path) == "kiro_crew.pack.mod"
    assert facts.module_name("src/kiro_crew/pack/__init__.py") == "kiro_crew.pack"
    assert facts.absolute("up", 2, path) == "kiro_crew.up"
    assert facts.absolute("", 1, path) == "kiro_crew.pack"
    assert facts.absolute("near", 1, "src/kiro_crew/pack/__init__.py") == "kiro_crew.pack.near"
    assert facts.absolute("json", 0, path) == "json"


@pytest.mark.parametrize(
    "old,new,functions,symbols",
    [
        ("A = 1\n", "# why\n\nA = (1)\n", set(), set()),
        ("A = 1\n", "A = 2\n", set(), {"A"}),
        ("def f():\n    return 1\n", "def f():\n    return 2\n", {"f"}, set()),
        ("def f(a): ...\n", "def f(b): ...\n", {"f"}, set()),
        ("def f(): ...\n", "async def f(): ...\n", {"f"}, set()),
        # What runs when the `def` runs changes the name too.
        ("def f(a=1): ...\n", "def f(a=2): ...\n", {"f"}, {"f"}),
        ("@a\ndef f(): ...\n", "@b\ndef f(): ...\n", {"f"}, {"f"}),
        # An inner function is a unit of its own.
        (
            "def f():\n    def g():\n        return 1\n",
            "def f():\n    def g():\n        return 2\n",
            {"f.<locals>.g"},
            set(),
        ),
        ("class C:\n    a = 1\n", "class C:\n    a = 2\n", set(), {"C.a"}),
        ("class C(A): ...\n", "class C(B): ...\n", set(), {"C"}),
        ("if x:\n    A = 1\n", "if y:\n    A = 1\n", set(), {"<flow>", "A"}),
        # What only a type checker reads never runs.
        ("if TYPE_CHECKING:\n    A = 1\n", "if t.TYPE_CHECKING:\n    A = 1\n", set(), set()),
        ("run(1)\n", "run(2)\n", set(), {"<stmt>"}),
        # A thing of its own is changed under its name, any other one under none.
        ("A = {}\nA['b'] = 1\n", "A = {}\nA['b'] = 2\n", set(), {"A"}),
        ("class C: ...\nC.a = 1\n", "class C: ...\nC.a = 2\n", set(), {"C", "a"}),
        ("import a\na.b = 1\n", "import a\na.b = 2\n", set(), {"<stmt>"}),
        ("globals()['A'] = 1\n", "globals()['A'] = 2\n", set(), {"<stmt>"}),
        # Bound twice, one symbol: a change of either arm changes it.
        (
            "if x:\n    A = 1\nelse:\n    A = 2\n",
            "if x:\n    A = 1\nelse:\n    A = 3\n",
            set(),
            {"A"},
        ),
        ("from a import b\n", "from c import b\n", set(), {"b"}),
        # Written the same, and bound in another case or after its use.
        (
            "if x:\n    A = 1\n    B = 2\nelse:\n    B = 3\n",
            "if x:\n    B = 2\nelse:\n    A = 1\n    B = 3\n",
            set(),
            {"A"},
        ),
        (
            "try:\n    from a import b\n    C = 1\nexcept E:\n    D = 1\n",
            "try:\n    from a import b\nexcept E:\n    C = 1\n    D = 1\n",
            set(),
            {"C"},
        ),
        ("A = 1\nB = A\nA = 2\n", "A = 1\nA = 2\nB = A\n", set(), {"B"}),
        # A call can change what it is given.
        (
            "A = {}\nB = len(A)\nA.update(c=1)\n",
            "A = {}\nA.update(c=1)\nB = len(A)\n",
            set(),
            {"B"},
        ),
        ("A = {}\nB = 1\nA.update(c=1)\n", "A = {}\nA.update(c=1)\nB = 1\n", set(), set()),
        ("A = 1\nB = 2\n", "B = 2\nA = 1\n", set(), set()),
    ],
)
def test_a_digest_changes_with_the_code_it_covers_and_nothing_else(
    old: str, new: str, functions: set[str], symbols: set[str]
) -> None:
    before, after = facts.read(old), facts.read(new)
    assert {n for n, d in before.functions.items() if after.functions[n] != d} == functions
    assert {n for n, d in before.symbols.items() if after.symbols[n] != d} == symbols


@pytest.mark.parametrize(
    "new,same",
    [
        ("A = 1\ndef f(b):\n    return 2\n", True),
        ("A = 2\ndef f(b):\n    return b\n", False),
        ("A = 1\nC = 1\ndef f(b):\n    return b\n", False),
        ("A = 1\ndef f(b, c=1):\n    return b\n", False),
    ],
)
def test_a_look_at_a_module_shows_all_but_what_its_functions_do(new: str, same: bool) -> None:
    old = facts.read("A = 1\ndef f(b):\n    return b\n")
    assert (facts.shape(facts.read(new)) == facts.shape(old)) is same


def test_a_docstring_changes_neither_a_class_nor_a_module() -> None:
    source = (
        '"""A module."""\nclass C:\n    "A class."\n    b = 1\n'
        '    def f(self):\n        "A method."\n        return __doc__\n    a = 2\n'
    )
    found, other = facts.read(source), facts.read(source.replace("A ", "The "))
    assert set(found.docstrings) == {"__doc__", "C.__doc__", "C.f.__doc__"}
    assert found.docstrings.keys() == other.docstrings.keys()
    assert not set(found.docstrings.values()) & set(other.docstrings.values())
    assert found.symbols == other.symbols
    # Who asks for it is known by the name.
    assert found.function_uses["C.f"] == {"__doc__"}
    assert facts.attributes(found) == {"C": ["C.b", "C.a"]}


def test_the_fast_way_to_the_functions_of_a_file_finds_the_same() -> None:
    outer = {row for row in facts.read(SOURCE).lines if "<locals>" not in row[2]}
    assert set(facts.function_lines(SOURCE)) == outer and len(outer) == 2
    assert facts.function_lines("def (") == []


@pytest.mark.parametrize(
    "new,accepted",
    [
        ("a: int\n    b: int = 0\n    c: int = field(default=1)", True),
        ("a: int\n    b: int = 0\n    c: int", False),
        ("a: int = 1\n    b: int = 0", True),
        ("a: int\n    b: int", False),
        ("b: int = 0\n    a: int = 1", False),
        ("a: int", False),
    ],
)
def test_a_made_constructor_changes_only_when_an_old_call_would(new: str, accepted: bool) -> None:
    source = "@dataclass\nclass C:\n    {}\n"
    old = facts.read(source.format("a: int\n    b: int = 0")).constructors["C"]
    assert (
        facts.accepts_old_calls(old, facts.read(source.format(new)).constructors["C"]) is accepted
    )
    plain = facts.read("class C:\n    a: int\n")
    assert plain.constructors == {}
    assert not old.is_tuple
    assert facts.read("class C(typing.NamedTuple):\n    a: int\n").constructors["C"].is_tuple


def test_a_line_leads_to_its_function_and_to_the_names_its_statement_binds() -> None:
    source = (
        "A = make()\n"  # 1
        "if A:\n"
        "    B = (\n"
        "        1\n"  # 4
        "    )\n"
        "register(A)\n"  # 6
        "@wrap\n"
        "def f():\n"  # 8
        "    def g():\n"
        "        return 1\n"  # 10
        "import a\n"
        "a.b = A\n"  # 12
    )
    found = facts.read(source)
    assert facts.bound_at(found.statements, 1) == {"A"}
    assert facts.bound_at(found.statements, 4) == {"B"}
    # The header of a block counts for all it binds; a bare call for every variable.
    assert facts.bound_at(found.statements, 2) == {"B"}
    assert facts.bound_at(found.statements, 6) == {"A", "B", "register"}
    assert facts.bound_at(found.statements, 7) == {"f"}
    # So does one that changes what the module did not make.
    assert facts.bound_at(found.statements, 12) == {"A", "B", "a"}
    assert facts.bound_at(found.statements, 0) is None
    lines = {line: facts.function_at(found.lines, line) for line in range(1, 11)}
    assert lines == {**dict.fromkeys(range(1, 7)), 7: "f", 8: "f", 9: "f.<locals>.g", 10: lines[9]}
