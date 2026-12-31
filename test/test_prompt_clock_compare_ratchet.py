"""A test that compares two built messages for equality freezes the prompt clock.

Every message ``build_message`` builds carries a ``[CURRENT DATE]`` line at minute
resolution. A test that builds twice and asserts the two are equal fails whenever a
minute ends between the builds, which a slow Windows runner hits on main. The
``frozen_prompt_clock`` fixture (rootdir ``conftest.py``) makes both builds read one
instant.

The scan reads every ``*.py`` under ``test/`` that calls ``build_message(`` and flags
an ``==`` (each link of an ``a == b == c`` chain) whose two sides are each a whole
build: a ``build_message`` call, a call to a function of the same file that returns
one unchanged (``_follow_up(builder)``), item ``0`` of a ``build_message`` pair (item
``1`` is the hook result), a name a test binds to one of those (``first = ...``,
``msg, _ = ...``), or a list of builds and its items (``held = [build(), build()]``,
``held[mode] = [build(t) for t in texts]``, then ``held[0]`` or ``held["off"]``). A
helper that returns something made from the build (``_contract(message)``, a
``re.sub`` that drops the date line) is not a whole build.

A flagged compare passes when its test requests a freezing fixture (as a parameter
or through ``usefixtures`` on the test, its class or the module's ``pytestmark``),
when an autouse fixture of its module or class is one, when the test patches the date
itself, or when the line carries ``# flake-ok: <reason>``. A freezing fixture is
``frozen_prompt_clock``, or a fixture of the same file that requests it or patches
``current_date_block`` or a ``datetime`` name. ``manual_clock`` alone freezes nothing
until it is installed, so it does not count.

It does not see a build made in another file's helper, a freeze made in another
file's fixture other than ``frozen_prompt_clock``, builds gathered by ``append``, a
build the test transforms before the compare (``first.replace(block, "")``), or
an ``!=`` (a date that differs makes ``!=`` pass, never fail).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_prompt_clock_compare_ratchet")

_BUILD = "build_message"
_FREEZER = "frozen_prompt_clock"
_PATCHES_THE_DATE = re.compile(
    r"current_date_block|setattr\([^\n]*[\"']datetime[\"']|datetime=True"
)
_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _called_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _is_build(node: ast.AST | None, builders: frozenset[str]) -> bool:
    """A whole build: a builder's call, or item ``0`` (the message) of ``build_message``'s pair."""
    if isinstance(node, ast.Subscript):
        index = node.slice
        return (
            _called_name(node.value) == _BUILD
            and isinstance(index, ast.Constant)
            and index.value == 0
        )
    return node is not None and _called_name(node) in builders


def _built_names(fn: _Function, builders: frozenset[str]) -> set[str]:
    """The names ``fn`` binds to a whole build (the first item of a tuple target)."""
    names: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign) or not _is_build(node.value, builders):
            continue
        for target in node.targets:
            if isinstance(target, (ast.Tuple, ast.List)) and target.elts:
                target = target.elts[0]
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


def _holds_builds(node: ast.AST, builders: frozenset[str], built: set[str]) -> bool:
    """A list or tuple display, or a comprehension, of whole builds."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return bool(node.elts) and all(
            _is_build(elt, builders) or (isinstance(elt, ast.Name) and elt.id in built)
            for elt in node.elts
        )
    if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
        return _is_build(node.elt, builders)
    return False


def _holder_names(fn: _Function, builders: frozenset[str], built: set[str]) -> set[str]:
    """The names ``fn`` binds to builds held in a list, or in a dict of such lists.

    ``held = [build(), build()]`` and ``held[key] = [build() for ...]`` both make
    ``held`` a holder, and any item of a holder is compared as a whole build.
    """
    names: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign) or not _holds_builds(node.value, builders, built):
            continue
        for target in node.targets:
            if isinstance(target, ast.Subscript):
                target = target.value
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


def _returns_a_whole_build(fn: _Function, builders: frozenset[str]) -> bool:
    returned = [node.value for node in ast.walk(fn) if isinstance(node, ast.Return) and node.value]
    if not returned:
        return False
    built = _built_names(fn, builders)
    return all(
        _is_build(value, builders) or (isinstance(value, ast.Name) and value.id in built)
        for value in returned
    )


def _builders(functions: list[_Function]) -> frozenset[str]:
    """``build_message`` and every function of the file that returns a whole build."""
    found = {_BUILD}
    grown = True
    while grown:
        grown = False
        for fn in functions:
            if fn.name in found or fn.name.startswith("test"):
                continue
            if _returns_a_whole_build(fn, frozenset(found)):
                found.add(fn.name)
                grown = True
    return frozenset(found)


def _params(fn: _Function) -> set[str]:
    args = fn.args
    return {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}


def _is_autouse_fixture(fn: _Function) -> bool:
    return any(
        isinstance(decorator, ast.Call)
        and any(
            keyword.arg == "autouse"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is True
            for keyword in decorator.keywords
        )
        for decorator in fn.decorator_list
    )


def _fixture_marks(decorators: Iterable[ast.expr]) -> set[str]:
    """The fixture names the ``pytest.mark.usefixtures(...)`` marks in ``decorators`` request."""
    names: set[str] = set()
    for decorator in decorators:
        if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)):
            continue
        if decorator.func.attr != "usefixtures":
            continue
        names.update(
            arg.value
            for arg in decorator.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        )
    return names


def _module_marks(tree: ast.Module) -> set[str]:
    """The fixture names a module-level ``pytestmark`` requests through ``usefixtures``."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets
        ):
            value = node.value
            marks = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
            return _fixture_marks(marks)
    return set()


def _tests(
    body: list[ast.stmt], freezers: set[str], frozen: bool
) -> Iterable[tuple[_Function, bool]]:
    """Each test of ``body`` and whether a fixture of its scope freezes the clock.

    A module's autouse fixture reaches every test of the module; a class's reaches the
    tests of that class and of the classes nested in it. A ``usefixtures`` mark on a
    class reaches the same tests, and one on a test reaches that test.
    """
    frozen = frozen or any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _is_autouse_fixture(node)
        and node.name in freezers
        for node in body
    )
    for node in body:
        if isinstance(node, ast.ClassDef):
            marked = bool(_fixture_marks(node.decorator_list) & freezers)
            yield from _tests(node.body, freezers, frozen or marked)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                marked = bool(_fixture_marks(node.decorator_list) & freezers)
                yield node, frozen or marked


def _equal_pairs(node: ast.Compare) -> Iterable[tuple[ast.expr, ast.expr]]:
    """The operand pairs an ``==`` chain compares: ``a == b == c`` is ``(a, b)``, ``(b, c)``."""
    operands = [node.left, *node.comparators]
    for index, op in enumerate(node.ops):
        if isinstance(op, ast.Eq):
            yield operands[index], operands[index + 1]


def unfrozen_compares(source: str) -> list[tuple[str, int]]:
    """``(test name, line)`` of each equality of two whole builds on a live clock."""
    if f"{_BUILD}(" not in source:
        return []
    tree = ast.parse(source)
    lines = source.splitlines()

    def text_of(fn: _Function) -> str:
        return "\n".join(lines[fn.lineno - 1 : fn.end_lineno])

    functions = [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    builders = _builders(functions)
    freezers = {_FREEZER} | {
        fn.name
        for fn in functions
        if not fn.name.startswith("test")
        and (_FREEZER in _params(fn) or _PATCHES_THE_DATE.search(text_of(fn)))
    }
    module_frozen = bool(_module_marks(tree) & freezers)
    found: list[tuple[str, int]] = []
    for fn, frozen_by_scope in _tests(tree.body, freezers, module_frozen):
        if frozen_by_scope or _params(fn) & freezers or _PATCHES_THE_DATE.search(text_of(fn)):
            continue
        built = _built_names(fn, builders)
        held = _holder_names(fn, builders, built)

        def whole_build(node: ast.AST) -> bool:
            if isinstance(node, ast.Name):
                return node.id in built or node.id in held
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
                if node.value.id in held:
                    return True
            return _is_build(node, builders)

        for node in ast.walk(fn):
            if not isinstance(node, ast.Compare):
                continue
            if not any(whole_build(a) and whole_build(b) for a, b in _equal_pairs(node)):
                continue
            if "# flake-ok:" in lines[node.lineno - 1]:
                continue
            found.append((fn.name, node.lineno))
    return found


def _test_files() -> list[Path]:
    own = Path(__file__).name
    return sorted(path for path in (ROOT / "test").rglob("*.py") if path.name != own)


def test_no_test_compares_two_builds_on_a_live_clock() -> None:
    offenders = [
        f"{path.relative_to(ROOT).as_posix()}:{line} {name}"
        for path in _test_files()
        for name, line in unfrozen_compares(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "these tests compare two built messages, whose [CURRENT DATE] line differs when "
        "a minute ends between the builds; request the frozen_prompt_clock fixture:\n"
        + "\n".join(offenders)
    )


_HELPER = """
def _follow_up(builder):
    msg, _ = builder.build_message("hi", False)
    return msg

def _block(builder):
    msg, _ = builder.build_message("hi", False)
    return _contract(msg)
"""


@pytest.mark.parametrize(
    "body",
    [
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "def test_x(b):\n    a, _ = b.build_message('x')\n"
        "    c, _ = b.build_message('x')\n    assert a == c\n",
        "class TestX:\n    def test_x(self, b):\n        a = b.build_message('x')[0]\n"
        "        assert a == b.build_message('x')[0]\n",
        "import pytest\n@pytest.fixture\ndef fixed(monkeypatch):\n"
        "    monkeypatch.setattr(s, 'current_date_block', f)\n"
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "def test_x(b, manual_clock):\n    first = _follow_up(b)\n"
        "    assert _follow_up(b) == first\n",
        "import pytest\nclass TestFrozen:\n    @pytest.fixture(autouse=True)\n"
        "    def _f(self, frozen_prompt_clock):\n        pass\n"
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "def test_x(b):\n    held = [_follow_up(b), _follow_up(b)]\n"
        "    assert _follow_up(b) == held[0] == held[1]\n",
        "def test_x(b):\n    held = {}\n    for m in ('off', 'on'):\n"
        "        held[m] = [_follow_up(b) for _ in range(2)]\n"
        "    assert held['on'] == held['off']\n",
        "def test_x(b):\n    first = _follow_up(b)\n    assert 'x' != _follow_up(b) == first\n",
    ],
)
def test_a_compare_of_two_builds_is_flagged(body: str) -> None:
    assert [name for name, _ in unfrozen_compares(_HELPER + body)] == ["test_x"]


@pytest.mark.parametrize(
    "body",
    [
        "def test_x(b, frozen_prompt_clock):\n    first = _follow_up(b)\n"
        "    assert _follow_up(b) == first\n",
        "def test_x(b, monkeypatch):\n    monkeypatch.setattr(s, 'current_date_block', f)\n"
        "    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "def test_x(b):\n    first = _follow_up(b)\n"
        "    assert _follow_up(b) == first  # flake-ok: one minute\n",
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) != first\n",
        "def test_x(b):\n    first = _follow_up(b)\n    assert 'hi' in first\n",
        "def test_x(b):\n    first = _block(b)\n    assert _block(b) == first\n",
        "def test_x(b):\n    assert b.build_message('x')[1] == b.build_message('x')[1]\n",
        "def test_x(b):\n    assert _follow_up(b)[:5] == _follow_up(b)[:5]\n",
        "import pytest\n@pytest.mark.usefixtures('frozen_prompt_clock')\n"
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "import pytest\n@pytest.mark.usefixtures('frozen_prompt_clock')\nclass TestX:\n"
        "    def test_x(self, b):\n        first = _follow_up(b)\n"
        "        assert _follow_up(b) == first\n",
        "import pytest\npytestmark = [pytest.mark.usefixtures('frozen_prompt_clock')]\n"
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "def test_x(b):\n    held = [_follow_up(b), _follow_up(b)]\n"
        "    assert held[0][:5] == held[1][:5]\n",
        "import pytest\nclass TestFrozen:\n    @pytest.fixture(autouse=True)\n"
        "    def _f(self, frozen_prompt_clock):\n        pass\n"
        "    def test_x(self, b):\n        first = _follow_up(b)\n"
        "        assert _follow_up(b) == first\n",
        "import pytest\n@pytest.fixture(autouse=True)\ndef _f(frozen_prompt_clock):\n    pass\n"
        "def test_x(b):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
        "import pytest\n@pytest.fixture\ndef fixed(monkeypatch):\n"
        "    monkeypatch.setattr(ctx, 'datetime', Frozen)\n"
        "def test_x(b, fixed):\n    first = _follow_up(b)\n    assert _follow_up(b) == first\n",
    ],
)
def test_a_frozen_or_unrelated_compare_is_not_flagged(body: str) -> None:
    assert unfrozen_compares(_HELPER + body) == []
