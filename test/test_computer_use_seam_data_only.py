"""The driver seam carries data, and no driver sets process-wide state.

Every ``ComputerUseBackend`` member takes and returns scalars, tuples, frozensets
and frozen dataclasses whose fields are data too, from ``types.py`` or from a module
of the package ``backend.py`` imports one from (``point_click.PointHit``, under
``TYPE_CHECKING``). So a driver never hands the gateway something that runs, the
gateway hands a driver nothing it calls, and a later move of the drivers into a child
process can carry each call as data. The one named exception is ``launch_app``'s
``permit`` and ``refuse_launched``: the caller's policy, which the driver applies to
the resolved identity before the spawn and to the window once it appears, and which
takes and returns data itself.

The process-wide half is a source scan: no module of the package writes
``os.environ`` or calls a process-wide DPI setter. DPI awareness stays thread-scoped
(``windows_ffi.dpi_awareness_scope``), because the process-wide setter cannot be
undone and changes every other surface of the gateway.

Each detector also runs against planted source, so a scan that silently matched
nothing fails here instead of passing.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew.computer_use import backend, linux_driver, macos_driver
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use import windows_driver
from kiro_crew.computer_use.driver_runtime import backend as upstream_backend
from kiro_crew.testing import fake_computer_use

_PACKAGE = Path(inspect.getfile(cu_types)).parent
_BACKEND = _PACKAGE / "backend.py"
_TYPES = _PACKAGE / "types.py"
_PACKAGE_NAME = "kiro_crew.computer_use."

#: Type names that carry data and nothing else.
_SCALARS = frozenset({"str", "int", "float", "bool", "bytes", "tuple", "frozenset"})
#: Every spelling of a callable annotation, and the one marker each leaves.
_CALLABLE_SPELLINGS = frozenset({"Callable", "typing.Callable", "collections.abc.Callable"})
_CALLABLE = "Callable"
_UNANNOTATED = "<unannotated>"
#: The seam's one named exception: ``launch_app``'s two policy callables.
_POLICY_CALLABLES = frozenset({("launch_app", "permit"), ("launch_app", "refuse_launched")})


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _is_frozen_dataclass(decorator: ast.expr) -> bool:
    if not isinstance(decorator, ast.Call):
        return False
    if _dotted(decorator.func) not in {"dataclass", "dataclasses.dataclass"}:
        return False
    return any(
        keyword.arg == "frozen"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in decorator.keywords
    )


class _Judge:
    """Says which names in an annotation are not data, against the modules records come from."""

    def __init__(self, *record_trees: ast.Module) -> None:
        self._records = {
            node.name: node
            for tree in record_trees
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and any(_is_frozen_dataclass(d) for d in node.decorator_list)
        }
        self._judged: dict[str, frozenset[str]] = {}

    def behaviour(self, annotation: "ast.expr | None") -> frozenset[str]:
        """The names in *annotation* that are not data. Empty means data only."""
        if annotation is None:
            return frozenset({_UNANNOTATED})
        found: set[str] = set()
        stack: list[ast.AST] = [annotation]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Constant):
                # A quoted annotation is parsed; ``None`` and the ``...`` of
                # ``tuple[str, ...]`` are data.
                if isinstance(node.value, str):
                    stack.append(ast.parse(node.value, mode="eval").body)
            elif isinstance(node, (ast.Name, ast.Attribute)):
                found |= self._name(_dotted(node))
            else:
                stack.extend(ast.iter_child_nodes(node))
        return frozenset(found)

    def _name(self, name: str) -> frozenset[str]:
        if name in _SCALARS:
            return frozenset()
        if name in _CALLABLE_SPELLINGS:
            return frozenset({_CALLABLE})
        record = self._records.get(name)
        if record is None:
            return frozenset({name})
        if name not in self._judged:
            # Marked data while its fields are read, so a record that holds itself
            # (directly or through another) is read once.
            self._judged[name] = frozenset()
            self._judged[name] = frozenset().union(
                *(
                    self.behaviour(field.annotation)
                    for field in record.body
                    if isinstance(field, ast.AnnAssign)
                )
            )
        return self._judged[name]


def _seam_members(backend_tree: ast.Module) -> dict[str, list[tuple[str, "ast.expr | None"]]]:
    """Each public ``ComputerUseBackend`` member, as its ``(parameter, annotation)`` pairs.

    A method's result is the pair named ``return``, and a class attribute's type the
    pair named ``value``.
    """
    [seam] = [
        node
        for node in backend_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ComputerUseBackend"
    ]
    members: dict[str, list[tuple[str, "ast.expr | None"]]] = {}
    for node in seam.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            arguments = node.args
            params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            params += [p for p in (arguments.vararg, arguments.kwarg) if p is not None]
            pairs = [(p.arg, p.annotation) for p in params if p.arg != "self"]
            members[node.name] = [*pairs, ("return", node.returns)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if not node.target.id.startswith("_"):
                members[node.target.id] = [("value", node.annotation)]
    return members


def _annotation_imports(tree: ast.Module) -> Iterator[ast.stmt]:
    """The module-level statements an annotation's names come from.

    Those at module level, and those under a module-level ``if TYPE_CHECKING:``, where
    ``backend.py`` keeps a record it names only in annotations so that importing the seam
    does not load the record's module.
    """
    for node in tree.body:
        if isinstance(node, ast.If) and _dotted(node.test) in {
            "TYPE_CHECKING",
            "typing.TYPE_CHECKING",
        }:
            yield from node.body
        else:
            yield node


def _record_sources(backend_source: str) -> list[str]:
    """``types.py`` and every package module ``backend.py`` imports an annotation's name from."""
    paths = [_TYPES]
    for node in _annotation_imports(ast.parse(backend_source)):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(_PACKAGE_NAME):
            path = _PACKAGE / f"{node.module[len(_PACKAGE_NAME):]}.py"
            if path.is_file() and path not in paths:
                paths.append(path)
    return [path.read_text(encoding="utf-8") for path in paths]


def _behaviour_on_the_seam(
    backend_source: str, *record_sources: str
) -> dict[tuple[str, str], frozenset[str]]:
    """Every ``(member, parameter)`` of the seam whose type is not data, with why."""
    judge = _Judge(*(ast.parse(source) for source in record_sources))
    found: dict[tuple[str, str], frozenset[str]] = {}
    for member, pairs in _seam_members(ast.parse(backend_source)).items():
        for param, annotation in pairs:
            kinds = judge.behaviour(annotation)
            if kinds:
                found[(member, param)] = kinds
    return found


def test_the_seam_carries_only_data_but_the_launch_policy() -> None:
    source = _BACKEND.read_text(encoding="utf-8")
    found = _behaviour_on_the_seam(source, *_record_sources(source))
    assert found == {key: frozenset({_CALLABLE}) for key in _POLICY_CALLABLES}


def test_a_record_from_another_package_module_is_judged_by_its_fields() -> None:
    """``point_target`` returns ``point_click.PointHit``, which is not in ``types.py``."""
    source = _BACKEND.read_text(encoding="utf-8")
    assert len(_record_sources(source)) > 1
    planted = "class ComputerUseBackend:\n    def a(self) -> Other: ...\n"
    other = (
        "from dataclasses import dataclass\n\n\n@dataclass(frozen=True)\n"
        "class Other:\n    done: 'Callable[[], None]'\n"
    )
    assert _behaviour_on_the_seam(planted, _PLANTED_TYPES) == {("a", "return"): {"Other"}}
    assert _behaviour_on_the_seam(planted, _PLANTED_TYPES, other) == {("a", "return"): {"Callable"}}


def test_the_seam_scan_reads_every_member_the_drivers_implement() -> None:
    members = set(_seam_members(ast.parse(_BACKEND.read_text(encoding="utf-8"))))
    assert members >= backend.ComputerUseBackend.__abstractmethods__
    assert {"window_bounds", "confines_points_natively"} <= members


_PLANTED_TYPES = """
from dataclasses import dataclass


@dataclass(frozen=True)
class Plain:
    name: str
    frame: "tuple[float, float] | None" = None
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class Carrier:
    done: "Callable[[], None]"


@dataclass(frozen=True)
class Nested:
    inner: Carrier


@dataclass
class Mutable:
    count: int
"""


@pytest.mark.parametrize(
    "method,expected",
    [
        ("def a(self, p: Plain, q: 'Plain | None' = None) -> Plain: ...", {}),
        ("def a(self, done: Callable[[], None]) -> Plain: ...", {("a", "done"): {"Callable"}}),
        ("def a(self, d: typing.Callable[[], None]) -> Plain: ...", {("a", "d"): {"Callable"}}),
        (
            "def a(self, p: Callable[[Hook], Plain]) -> Plain: ...",
            {("a", "p"): {"Callable", "Hook"}},
        ),
        ("def a(self, p: 'Hook') -> Plain: ...", {("a", "p"): {"Hook"}}),
        ("def a(self, p) -> Plain: ...", {("a", "p"): {_UNANNOTATED}}),
        ("def a(self, p: Plain): ...", {("a", "return"): {_UNANNOTATED}}),
        ("def a(self) -> Iterator[Plain]: ...", {("a", "return"): {"Iterator"}}),
        ("def a(self, c: Carrier) -> Plain: ...", {("a", "c"): {"Callable"}}),
        ("def a(self, n: Nested) -> Plain: ...", {("a", "n"): {"Callable"}}),
        ("def a(self, m: Mutable) -> Plain: ...", {("a", "m"): {"Mutable"}}),
        ("def a(self, *hooks: object) -> Plain: ...", {("a", "hooks"): {"object"}}),
        ("def a(self, *, sink: 'list[str]') -> Plain: ...", {("a", "sink"): {"list"}}),
        ("hook: 'Callable[[], None] | None' = None", {("hook", "value"): {"Callable"}}),
    ],
)
def test_the_seam_scan_finds_planted_behaviour(
    method: str, expected: dict[tuple[str, str], set[str]]
) -> None:
    planted = f"class ComputerUseBackend:\n    {method}\n"
    found = _behaviour_on_the_seam(planted, _PLANTED_TYPES)
    assert found == {key: frozenset(kinds) for key, kinds in expected.items()}


def _shipped_backends() -> Iterator[type]:
    """Every backend class the package ships, found from the seam down."""
    stack = list(backend.ComputerUseBackend.__subclasses__())
    seen: set[type] = set()
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        stack.extend(cls.__subclasses__())
        # A test module's own subclass is not shipped, and whether one exists
        # depends on which modules this process collected.
        if cls.__module__.startswith("kiro_crew."):
            yield cls


def test_no_shipped_driver_widens_a_seam_method() -> None:
    """A parameter only one driver takes is one the gateway could pass it a callback through."""
    shipped = {cls.__qualname__: cls for cls in _shipped_backends()}
    assert {
        backend.UnsupportedBackend.__qualname__,
        macos_driver.MacOSBackend.__qualname__,
        windows_driver.WindowsBackend.__qualname__,
        linux_driver.LinuxBackend.__qualname__,
        upstream_backend.CuaBackend.__qualname__,
        fake_computer_use.FakeComputerUseBackend.__qualname__,
    } <= set(shipped)
    seam = {
        name: member
        for name, member in vars(backend.ComputerUseBackend).items()
        if not name.startswith("_") and inspect.isfunction(member)
    }
    widened = []
    for qualname, cls in sorted(shipped.items()):
        for name, base in seam.items():
            override = vars(cls).get(name)
            if not inspect.isfunction(override):
                continue
            want = [
                (p.name, p.kind, p.default) for p in inspect.signature(base).parameters.values()
            ]
            have = [
                (p.name, p.kind, p.default) for p in inspect.signature(override).parameters.values()
            ]
            if have != want:
                widened.append(f"{qualname}.{name}")
    assert widened == []


def _package_trees() -> Iterator[tuple[str, ast.Module]]:
    """``(file, tree)`` for every module of the package, none skipped."""
    for path in sorted(_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        yield path.relative_to(_PACKAGE).as_posix(), tree


#: ``os.environ`` methods that only read. Any other method call counts as a write.
_ENVIRON_READS = frozenset(
    {"get", "copy", "items", "keys", "values", "__contains__", "__getitem__", "__iter__"}
)
_ENVIRON_NAMES = frozenset({"environ", "environb"})
_ENV_SETTERS = frozenset({"putenv", "unsetenv"})


def _stored_into(target: ast.expr) -> Iterator[ast.expr]:
    """The expressions an assignment or ``del`` target writes, unpacking included."""
    if isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _stored_into(element)
    elif isinstance(target, ast.Starred):
        yield from _stored_into(target.value)
    else:
        yield target


def _environ_writes(tree: ast.Module) -> list[int]:
    """Lines where *tree* writes the process environment directly."""
    os_names = {"os"}
    environ_names: set[str] = set()
    setter_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names |= {a.asname or a.name for a in node.names if a.name == "os"}
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name in _ENVIRON_NAMES:
                    environ_names.add(alias.asname or alias.name)
                elif alias.name in _ENV_SETTERS:
                    setter_names.add(alias.asname or alias.name)

    def is_environ(expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in environ_names
        return (
            isinstance(expr, ast.Attribute)
            and expr.attr in _ENVIRON_NAMES
            and isinstance(expr.value, ast.Name)
            and expr.value.id in os_names
        )

    def is_setter(func: ast.expr) -> bool:
        if isinstance(func, ast.Name):
            return func.id in setter_names
        return (
            isinstance(func, ast.Attribute)
            and func.attr in _ENV_SETTERS
            and isinstance(func.value, ast.Name)
            and func.value.id in os_names
        )

    lines: set[int] = set()
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets = list(node.targets)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        written = (t for raw in targets for t in _stored_into(raw))
        if isinstance(node, ast.stmt) and any(
            is_environ(t) or (isinstance(t, ast.Subscript) and is_environ(t.value)) for t in written
        ):
            lines.add(node.lineno)
        if isinstance(node, ast.Call):
            func = node.func
            mutator = (
                isinstance(func, ast.Attribute)
                and is_environ(func.value)
                and func.attr not in _ENVIRON_READS
            )
            if mutator or is_setter(func):
                lines.add(node.lineno)
    return sorted(lines)


def test_no_module_writes_the_process_environment() -> None:
    """A child gets an environment of its own; the gateway's stays the operator's."""
    writes = {name: lines for name, tree in _package_trees() if (lines := _environ_writes(tree))}
    assert writes == {}


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.environ['A'] = '1'\n",
        "import os\nos.environ['A'] += '1'\n",
        "import os\nos.environ['A']: str = '1'\n",
        "import os\na, os.environ['A'] = 1, '1'\n",
        "import os\ndel os.environ['A']\n",
        "import os\nos.environ = {}\n",
        "import os\nos.environ |= {'A': '1'}\n",
        "import os\nos.environ.update(A='1')\n",
        "import os\nos.environ.setdefault('A', '1')\n",
        "import os\nos.environ.pop('A', None)\n",
        "import os\nos.environ.clear()\n",
        "import os\nos.environb[b'A'] = b'1'\n",
        "import os\nos.putenv('A', '1')\n",
        "import os\nos.unsetenv('A')\n",
        "import os as _os\n_os.environ['A'] = '1'\n",
        "from os import environ\nenviron['A'] = '1'\n",
        "from os import environ as env\nenv.update(A='1')\n",
        "from os import putenv\nputenv('A', '1')\n",
        "def f():\n    import os\n    os.environ['A'] = '1'\n",
    ],
)
def test_the_environment_scan_finds_each_write(source: str) -> None:
    assert _environ_writes(ast.parse(source)) != []


def test_the_environment_scan_lets_reads_pass() -> None:
    source = (
        "import os\n"
        "a = os.environ.get('A')\n"
        "b = dict(os.environ)\n"
        "c = os.environ['A']\n"
        "d = {**os.environ, 'PATH': '/usr/bin'}\n"
        "e = 'A' in os.environ\n"
        "f = os.environ if a is None else a\n"
        "g = {}\n"
        "g[os.environ['A']] = 1\n"
    )
    assert _environ_writes(ast.parse(source)) == []


#: Every process-wide DPI setter Windows has carries this name prefix
#: (``SetProcessDPIAware``, ``SetProcessDpiAwareness``,
#: ``SetProcessDpiAwarenessContext``). The thread setter does not.
_PROCESS_DPI_SETTER = "setprocessdpi"


def _dpi_setter_uses(tree: ast.Module) -> list[int]:
    """Lines where *tree* names a process-wide DPI setter in code.

    Names, attributes, imports and string values all count, because a native
    function is bound by its name as a string. A docstring does not, so prose can
    say why the setter is never called.
    """
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            named = (node.id, node.lineno)
        elif isinstance(node, ast.Attribute):
            named = (node.attr, node.lineno)
        elif isinstance(node, ast.alias):
            named = (node.name, node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            named = ("" if id(node) in prose else node.value, node.lineno)
        else:
            continue
        text, line = named
        if _PROCESS_DPI_SETTER in text.lower():
            lines.add(line)
    return sorted(lines)


def test_no_module_sets_dpi_awareness_for_the_whole_process() -> None:
    uses = {name: lines for name, tree in _package_trees() if (lines := _dpi_setter_uses(tree))}
    assert uses == {}


@pytest.mark.parametrize(
    "source",
    [
        "import ctypes\nctypes.windll.shcore.SetProcessDpiAwareness(2)\n",
        "import ctypes\nctypes.windll.user32.SetProcessDPIAware()\n",
        "fn = getattr(user32, 'SetProcessDpiAwarenessContext')\n",
        "SPECS = [('user32', 'SetProcessDpiAwarenessContext', None, [])]\n",
        "from somewhere import SetProcessDpiAwareness\n",
        "def f():\n    return user32.SetProcessDpiAwarenessContext(-4)\n",
    ],
)
def test_the_dpi_scan_finds_each_process_wide_setter(source: str) -> None:
    assert _dpi_setter_uses(ast.parse(source)) != []


def test_the_dpi_scan_lets_the_thread_scope_and_prose_pass() -> None:
    source = (
        '"""SetProcessDpiAwarenessContext is never called: it cannot be undone."""\n'
        "def scope():\n"
        '    """The thread setter, never SetProcessDpiAwareness."""\n'
        "    return user32.SetThreadDpiAwarenessContext(-4)\n"
    )
    assert _dpi_setter_uses(ast.parse(source)) == []
