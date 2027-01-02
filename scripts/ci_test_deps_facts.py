"""What one Python source defines, and which names each piece of it uses.

`read` splits a source into units of two kinds:

* a **function**, under the name the interpreter gives it (`Class.method`,
  `outer.<locals>.inner`). Its code is its own: a function defined inside it is
  a unit of its own, of which only the decorators and defaults belong outside;
* a **symbol**, a name that a statement binds when the module is imported:
  `NAME`, `Class`, `Class.attribute`. What binds no name, or changes a thing the module did
  not make, is filed under `<flow>` (the condition of an `if`, the header of a loop or a
  `with`) or `<stmt>`.

A unit has a digest, which changes with its code and not with comments, blank
lines or its place in the file, except that a symbol's also changes when it moves into
another arm of an `if` or a `try`, or above a name it uses or a bare call that is given one.
It has the names it uses too:

* `NAME`, a variable, when the file itself binds it outside a function. Python finds
  any other variable in the function or among the builtins;
* `.NAME`, an attribute, a keyword, or a string that looks like a name, because much
  is looked up by a name held in a string. Strings in a table of plain data are not
  counted: such a table refers to nothing by itself. Nor is `modules` in `sys.modules`:
  what belongs to the standard library is not the repository's;
* an `Import`, also one inside a function, or a string such as `kiro_crew.a.b`;
* `vars()` and `dir()`, the two builtins that list names.

A `def` is both. Its function digest covers the signature and the body. Its
symbol digest covers only what runs when the `def` runs, decorators and
defaults, so an edit of a body is not a change of the name.

Code can also look at what a module, a class or a function is made of: at its names and
what they stand for, or at a signature (`LOOKS`). What it sees then is the `shape` of the
file. Docstrings are kept apart (`Facts.docstrings`): only code that asks for `__doc__`
sees one.

`scripts/ci_test_deps_select.py` compares two versions of a file with this, and
`scripts/ci_test_deps_bundle.py` stores the names per unit. Standard library only,
and any Python the repository supports: CI runs it with the system interpreter.
"""

from __future__ import annotations

import ast
import hashlib
import itertools
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from typing import NamedTuple

FLOW = "<flow>"
STATEMENT = "<stmt>"
#: Longest string that can be a name something is looked up by.
NAME_CHARS = 200
#: Calls that only build plain data.
_DATA = frozenset({"frozenset", "set", "dict", "tuple", "list", "MappingProxyType"})
#: Fields that say nothing about what the code does.
_SKIPPED_FIELDS = frozenset({"ctx", "type_comment", "kind", "type_ignores"})
#: What a string that names something in the repository begins with.
_ROOTS = ("kiro_crew.", "test.", "scripts.")
#: The repository has a top-level package of this name too.
_LIBRARY = sys.stdlib_module_names - {"test"}
#: Base classes whose subclasses get a constructor made from their fields.
_RECORD_BASES = frozenset({"NamedTuple", "TypedDict", "BaseModel", "Struct"})

#: What code that looks at the make-up of a module, a class or a function uses for it. The
#: last three are the index that a facade keeps of its parts (`kiro_crew._facade_mirror`).
LOOKS = frozenset(
    "vars() dir() .__dict__ .__all__ .__annotations__ .signature signature .getattr_static"
    " .getfullargspec .getmembers .get_annotations .get_type_hints get_type_hints"
    " .INDEX_ATTRIBUTE ._EXPORTS ._MIRROR".split()
)

#: Calls that take a path, or a part of one.
_TAKE_PATHS = frozenset(
    "Path PurePath PurePosixPath join joinpath with_name open glob iglob rglob listdir scandir"
    " walk".split()
)

_Function = (ast.FunctionDef, ast.AsyncFunctionDef)
_Block = (ast.If, ast.Try, ast.With, ast.For, ast.While, getattr(ast, "TryStar", ast.Try))


class Import(NamedTuple):
    """`from <dots><module> import <name>`, or a string that names the same, in one unit."""

    module: str
    #: Empty for `import module`.
    name: str
    level: int
    #: The function it is in, or else the symbol it is part of or binds.
    unit: str
    in_function: bool


class Constructor(NamedTuple):
    """The constructor a class gets from its fields."""

    keyword_only: bool
    #: Each field, and whether it may be left out.
    fields: tuple[tuple[str, bool], ...]
    #: Of a `NamedTuple`: whoever unpacks it, counts it or compares it sees every field.
    is_tuple: bool = False


class Statement(NamedTuple):
    """An import-time statement's lines, and the names of the module it can change."""

    first: int
    last: int
    names: frozenset[str]


class Facts(NamedTuple):
    #: Function or symbol -> digest of its code.
    functions: dict[str, str]
    symbols: dict[str, str]
    #: `f.__doc__` of a function or a class, `__doc__` of the module -> digest of the text.
    docstrings: dict[str, str]
    #: Function or symbol -> the names it uses.
    function_uses: dict[str, set[str]]
    symbol_uses: dict[str, set[str]]
    imports: list[Import]
    constructors: dict[str, Constructor]
    statements: list[Statement]
    #: First and last line of each function, and its name.
    lines: list[tuple[int, int, str]]
    #: The modules that its tables of plain data name: a facade lists its parts so.
    named: set[str]


class _Code:
    """The code of one unit as text, and the names it uses, from one walk."""

    def __init__(
        self,
        nodes: Iterable[ast.AST] = (),
        library: Collection[str] = (),
        strings: bool = True,
    ) -> None:
        self.text: list[str] = []
        self.names: set[str] = set()
        #: (module, name, level) of each import, and of each string that reads like one.
        self.imports: set[tuple[str, str, int]] = set()
        self.library = library
        self.strings = strings
        for node in nodes:
            self.add(node)

    def add(self, node: ast.AST) -> None:
        if isinstance(node, _Function):
            self.text.append(f"def {node.name}")
            for child in _evaluated(node):
                self.add(child)
            return
        if isinstance(node, ast.Name):
            self.names.add(node.id)
        elif isinstance(node, ast.Attribute):
            name = "." + node.attr
            if name in LOOKS or _first_name(node, ast.Attribute) not in self.library:
                self.names.add(name)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("vars", "dir"):
            self.names.add(f"{node.func.id}()")  # type: ignore[attr-defined]
        elif isinstance(node, ast.keyword):
            self.names.update(["." + node.arg] if node.arg else ())
        elif isinstance(node, ast.Constant) and self.strings and isinstance(node.value, str):
            self.string(node.value)
        elif isinstance(node, ast.Import):
            self.imports.update((name, "", 0) for a in node.names for name in _bound_modules(a))
        elif isinstance(node, ast.ImportFrom):
            self.imports.update((node.module or "", a.name, node.level) for a in node.names)
        self.text.append(type(node).__name__)
        for name in node._fields:
            if name in _SKIPPED_FIELDS:
                continue
            value = getattr(node, name, None)
            if isinstance(value, ast.AST):
                self.add(value)
            elif isinstance(value, list):
                self.text.append("[")
                for item in value:
                    if isinstance(item, ast.AST):
                        self.add(item)
                    else:
                        self.text.append(repr(item))
                self.text.append("]")
            else:
                self.text.append(repr(value))

    def string(self, text: str) -> None:
        if len(text) < NAME_CHARS and text.replace(".", "").replace("_", "").isalnum():
            module, _, last = text.rpartition(".")
            self.names.add("." + last)
            if text.startswith(_ROOTS):
                self.imports.add((module, last, 0))
        elif "import *" in text:
            self.names.add(".__all__")

    def digest(self) -> str:
        data = "\n".join(self.text).encode("utf-8", "surrogatepass")
        return hashlib.sha256(data).hexdigest()[:16]


def _bound_modules(alias: ast.alias) -> list[str]:
    """The modules an `import` gives access to: `import a.b` binds `a`, and `a.b` is below it."""
    parts = alias.name.split(".")
    first = len(parts) if alias.asname else 1
    return [".".join(parts[:end]) for end in range(first, len(parts) + 1)]


def _evaluated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.expr]:
    """What runs when the `def` itself runs."""
    yield from node.decorator_list
    yield from (default for default in (*node.args.defaults, *node.args.kw_defaults) if default)


def _plain_data(statement: ast.stmt) -> bool:
    """Whether the statement only binds literals."""
    for node in ast.walk(statement):
        if isinstance(node, (*_Function, ast.ClassDef, ast.Lambda, ast.Compare)):
            return False
        if isinstance(node, ast.Call) and _last_name(node.func) not in _DATA:
            return False
    return True


def _modules_in(node: ast.AST) -> Iterator[str]:
    """The strings in *node* that can name a module of the repository."""
    for found in ast.walk(node):
        if isinstance(found, ast.Constant) and isinstance(found.value, str):
            if found.value.startswith(_ROOTS):
                yield found.value


def _last_name(node: ast.AST) -> str:
    """`b` of `a.b`, `b(...)` and `b[...]`."""
    while isinstance(node, (ast.Call, ast.Subscript)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return getattr(node, "attr", getattr(node, "id", ""))


def _first_name(node: ast.expr, *through: type) -> str:
    """`a` of `a.b`, `a.b[...].c` and `a(...).b`; empty when it does not begin with a name."""
    while isinstance(node, through or (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else ""


def _library_names(tree: ast.Module) -> frozenset[str]:
    """The names that stand for something of the standard library wherever the file uses them."""
    library, others = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                module = alias.name if isinstance(node, ast.Import) else node.module or ""
                outside = module.partition(".")[0] in _LIBRARY and not getattr(node, "level", 0)
                (library if outside else others).add(alias.asname or alias.name.partition(".")[0])
        elif isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                others.add(node.id)
        elif isinstance(node, ast.arg):
            others.add(node.arg)
        elif not isinstance(node, ast.alias):  # def, class, `except ... as`, `case`
            others.add(getattr(node, "name", None) or getattr(node, "rest", None) or "")
    return frozenset(library - others)


def _targets(statement: ast.stmt, made: Collection[str]) -> list[str]:
    """Names a plain statement binds or changes: `A`, `A` and `b` of `A.b = ...`, `T` of `T[0] = ...`.

    No name when it changes something else than what the module has *made*, such as a thing
    it imported or what `globals()` returns: that can matter to anyone.
    """
    if isinstance(statement, ast.Assign):
        nodes: list[ast.expr] = list(statement.targets)
    elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
        nodes = [statement.target]
    else:
        return []
    found = []
    while nodes:
        node = nodes.pop(0)
        if isinstance(node, (ast.Tuple, ast.List)):
            nodes += node.elts
        elif isinstance(node, ast.Starred):
            nodes.append(node.value)
        elif isinstance(node, ast.Name) or _first_name(node) in made:
            found += [_last_name(node), _first_name(node)]
        else:
            return []
    return [name for name in dict.fromkeys(found) if name]


def _made(tree: ast.Module) -> frozenset[str]:
    """The names that the module binds to something of its own, and not to what it imports."""
    made, imported = set(), set()
    nodes: list[ast.AST] = [*tree.body]
    while nodes:
        node = nodes.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imported.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, (*_Function, ast.ClassDef)):
            made.add(node.name)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            made.add(node.id)
        if not isinstance(node, _Function):
            nodes.extend(ast.iter_child_nodes(node))
    return frozenset(made - imported)


def _constructor(node: ast.ClassDef) -> Constructor | None:
    """The constructor made from the fields of *node*, if it is of a kind that gets one."""
    decorators = [d for d in node.decorator_list if "dataclass" in _last_name(d)]
    if not decorators and not any(_last_name(base) in _RECORD_BASES for base in node.bases):
        return None
    keyword_only = any(
        keyword.arg == "kw_only" and getattr(keyword.value, "value", False) is True
        for decorator in decorators
        if isinstance(decorator, ast.Call)
        for keyword in decorator.keywords
    )
    fields = tuple(
        (item.target.id, _optional(item.value))
        for item in node.body
        if isinstance(item, ast.AnnAssign)
        and isinstance(item.target, ast.Name)
        and "ClassVar" not in ast.dump(item.annotation)
    )
    is_tuple = any(_last_name(base) == "NamedTuple" for base in node.bases)
    return Constructor(keyword_only, fields, is_tuple)


def _optional(value: ast.expr | None) -> bool:
    """Whether a field with this right-hand side may be left out of the call."""
    if not isinstance(value, ast.Call) or _last_name(value.func) not in ("field", "Field"):
        return value is not None
    return (_last_name(value.func) == "Field" and bool(value.args)) or any(
        keyword.arg in ("default", "default_factory")
        or (keyword.arg == "init" and getattr(keyword.value, "value", True) is False)
        for keyword in value.keywords
    )


def accepts_old_calls(old: Constructor, new: Constructor) -> bool:
    """Whether every call the *old* constructor took still means the same to the *new* one."""
    now = dict(new.fields)
    before = dict(old.fields)
    return (
        all(name in now and (now[name] or not optional) for name, optional in old.fields)
        and all(optional for name, optional in new.fields if name not in before)
        and old.keyword_only == new.keyword_only
        and (
            new.keyword_only
            or [name for name, _ in new.fields][: len(old.fields)] == [n for n, _ in old.fields]
        )
    )


class _Reader:
    def __init__(self, library: frozenset[str], made: frozenset[str]) -> None:
        self.facts = Facts({}, {}, {}, {}, {}, [], {}, [], [], set())
        self.library = library
        self.made = made
        #: The blocks around the statement being read, and the arm of each it is in.
        self.arms: list[str] = []
        #: Each binding of a symbol in the order of the file, and the names it uses.
        self.bindings: list[tuple[str, set[str]]] = []

    def code(self, nodes: Iterable[ast.AST], strings: bool = True) -> _Code:
        return _Code(nodes, self.library, strings)

    def body(self, statements: Iterable[ast.stmt], prefix: str = "") -> None:
        """The statements of a module or, with a *prefix*, of a class."""
        for statement in statements:
            self.statement(statement, prefix)

    def docstring(self, owner: str, body: list[ast.stmt]) -> None:
        first = body[0] if body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            digest = self.code([first], strings=False).digest()
            self.facts.docstrings[f"{owner}.__doc__" if owner else "__doc__"] = digest

    def statement(self, node: ast.stmt, prefix: str) -> None:
        if isinstance(node, _Function):
            self.function(node, prefix + node.name)
            self.symbol(prefix + node.name, self.code(_evaluated(node)), "def")
            self.docstring(prefix + node.name, node.body)
        elif isinstance(node, ast.ClassDef):
            name = prefix + node.name
            head = (*node.bases, *node.keywords, *node.decorator_list)
            self.symbol(name, self.code(head), "class")
            constructor = _constructor(node)
            if constructor:
                self.facts.constructors[name] = constructor
            self.docstring(name, node.body)
            self.body(node.body, name + ".")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            self.imported(node, prefix)
        elif isinstance(node, _Block):
            self.block(node, prefix)
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            plain = _plain_data(node)
            code = self.code([node], strings=not plain)
            if plain:
                self.facts.named.update(_modules_in(node))
            for name in _targets(node, self.made) or [STATEMENT]:
                self.symbol(prefix + name, code)

    def block(self, node: ast.stmt, prefix: str) -> None:
        children = list(ast.iter_child_nodes(node))
        handlers = [child for child in children if isinstance(child, ast.ExceptHandler)]
        header = [child for child in children if isinstance(child, (ast.expr, ast.withitem))]
        header += [handler.type for handler in handlers if handler.type]
        for_types = isinstance(node, ast.If) and _last_name(node.test) == "TYPE_CHECKING"
        code = self.code(header)
        if header and not for_types:
            self.symbol(prefix + FLOW, code)
        arms = [(name, getattr(node, name, [])) for name in ("body", "orelse", "finalbody")]
        arms += [(f"handler {number}", handler.body) for number, handler in enumerate(handlers)]
        begins = type(node).__name__ + ("" if for_types else f" {code.digest()}")
        for arm, statements in arms:
            self.arms.append(f"{begins} {arm}")
            self.body(statements, prefix)
            self.arms.pop()

    def imported(self, node: ast.Import | ast.ImportFrom, prefix: str) -> None:
        for alias in node.names:
            if isinstance(node, ast.Import):
                name = alias.asname or alias.name.partition(".")[0]
                entries = [(module, "", 0) for module in _bound_modules(alias)]
            else:
                name = alias.asname or alias.name
                entries = [(node.module or "", alias.name, node.level)]
            code = _Code()
            code.text.append(repr(entries))
            code.imports.update(entries)
            self.symbol(prefix + name, code)

    def symbol(self, name: str, code: _Code, kind: str = "") -> None:
        """A name bound twice, in both arms of an `if`, is one symbol."""
        digest = "".join([kind, code.digest(), *self.arms])
        self.facts.symbols[name] = self.facts.symbols.get(name, "") + digest
        self.bindings.append((name, code.names))
        self.facts.symbol_uses.setdefault(name, set()).update(code.names)
        self.facts.imports.extend(Import(*entry, name, False) for entry in code.imports)

    def in_order(self) -> None:
        """Have the digest of a symbol say which names it uses before all of their bindings. A
        bare call such as `TABLE.update(...)` counts as one: it can change what it is given."""

        def binds(name: str, uses: set[str]) -> set[str]:
            return {use for use in uses if use[0] != "."} if name == STATEMENT else {name}

        left = Counter(bound for binding in self.bindings for bound in binds(*binding))
        for name, uses in self.bindings:
            left.subtract(binds(name, uses))
            early = sorted(f"{used} {left[used]}" for used in uses if left[used])
            self.facts.symbols[name] += "".join(early)

    def function(self, node: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> None:
        body = self.code(node.body)
        returns = [node.returns] if node.returns else []
        signature = self.code([node.args, *node.decorator_list, *returns])
        signature.text.append(type(node).__name__)  # calling an `async def` gives a coroutine
        functions = self.facts.functions
        functions[name] = functions.get(name, "") + body.digest() + signature.digest()
        self.facts.lines.append((_first_line(node), node.end_lineno or node.lineno, name))
        self.facts.function_uses.setdefault(name, set()).update(body.names)
        self.facts.imports.extend(Import(*entry, name, True) for entry in body.imports)
        self.nested(node.body, name + ".<locals>.")

    def nested(self, nodes: Iterable[ast.AST], prefix: str) -> None:
        """The functions defined among *nodes*, at any depth outside another function."""
        for node in nodes:
            if isinstance(node, _Function):
                self.function(node, prefix + node.name)
            elif isinstance(node, ast.ClassDef):
                self.nested(node.body, prefix + node.name + ".")
            elif not isinstance(node, ast.expr):
                self.nested(ast.iter_child_nodes(node), prefix)


def _first_line(node: ast.stmt) -> int:
    """Where a statement begins, its decorators included."""
    return min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))])


def _statements(
    body: Iterable[ast.stmt], variables: frozenset[str], made: frozenset[str]
) -> Iterator[Statement]:
    for node in body:
        first = _first_line(node)
        last = node.end_lineno or node.lineno
        if isinstance(node, (*_Function, ast.ClassDef)):
            yield Statement(first, last, frozenset({node.name}))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound = (alias.asname or alias.name.split(".")[0] for alias in node.names)
            yield Statement(first, last, frozenset(bound))
        elif isinstance(node, _Block):
            inside: list[Statement] = []
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    inside += _statements([child], variables, made)
                elif isinstance(child, ast.ExceptHandler):
                    inside += _statements(child.body, variables, made)
            # Its header decides what runs of the rest.
            yield Statement(first, last, frozenset().union(*(s.names for s in inside)))
            yield from inside
        else:
            # A bare call can change any variable, and the objects it is given.
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            yield Statement(first, last, frozenset(_targets(node, made)) or variables | used)


def _variables(facts: Facts, tree: ast.Module) -> frozenset[str]:
    """The names the module binds by an assignment."""
    found = {
        node.id
        for statement in _plain_statements(tree.body)
        for node in ast.walk(statement)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    }
    return frozenset(found & facts.symbols.keys())


def _plain_statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    for node in body:
        if isinstance(node, _Block):
            children = list(ast.iter_child_nodes(node))
            yield from _plain_statements(c for c in children if isinstance(c, ast.stmt))
            for child in children:
                if isinstance(child, ast.ExceptHandler):
                    yield from _plain_statements(child.body)
        elif not isinstance(node, (*_Function, ast.ClassDef)):
            yield node


def read(source: str) -> Facts:
    """The facts of one source. Raises `SyntaxError` or `ValueError` when it is not Python."""
    tree = ast.parse(source)
    made = _made(tree)
    reader = _Reader(_library_names(tree), made)
    reader.docstring("", tree.body)
    reader.body(tree.body)
    reader.in_order()
    facts = reader.facts
    facts.statements.extend(_statements(tree.body, _variables(facts, tree), made))
    bound = {name.rpartition(".")[2] for name in facts.symbols} | {"vars()", "dir()", "__doc__"}
    for uses in (*facts.function_uses.values(), *facts.symbol_uses.values()):
        uses.intersection_update({name for name in uses if name[0] == "." or name in bound})
    return facts


def imports(facts: Facts) -> set[tuple[str, str, int]]:
    """What a module imports when it is imported itself."""
    return {found[:3] for found in facts.imports if not found.in_function}


def runs_by_itself(facts: Facts, name: str) -> bool:
    """Whether pytest runs a function that no test asks for: an `autouse` fixture, or a hook."""
    return name.startswith("pytest_") or ".autouse" in facts.symbol_uses.get(name, ())


def signature(digest: str) -> str:
    """The half of a function's digest that is its signature's (`_Reader.function`)."""
    return "".join(digest[at + 16 : at + 32] for at in range(0, len(digest), 32))


def shape(facts: Facts) -> tuple[set[tuple[str, str]], dict[str, str]]:
    """What a look at the module, its classes and its functions shows: signatures, and names
    with what they stand for."""
    signatures = {
        (name, signature(digest))
        for name, digest in facts.functions.items()
        if "<locals>" not in name
    }
    return signatures, facts.symbols


def attributes(facts: Facts) -> dict[str, list[str]]:
    """The attributes of each class that are not methods, in the order the class lists them."""
    found: dict[str, list[str]] = {}
    for name in facts.symbols:
        owner = name.rpartition(".")[0]
        if owner and name not in facts.functions:
            found.setdefault(owner, []).append(name)
    return found


def function_lines(source: str) -> list[tuple[int, int, str]]:
    """`Facts.lines` without the functions inside others, and faster than `read`. Empty when the
    source is not Python."""
    try:
        bodies: list[tuple[str, ast.AST]] = [("", ast.parse(source))]
    except (SyntaxError, ValueError, RecursionError):
        return []
    found = []
    while bodies:
        prefix, node = bodies.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _Function):
                name = prefix + child.name
                found.append((_first_line(child), child.end_lineno or child.lineno, name))
            elif isinstance(child, (ast.stmt, ast.ExceptHandler)):
                inside = f"{child.name}." if isinstance(child, ast.ClassDef) else ""
                bodies.append((prefix + inside, child))
    return found


def path_strings(source: str) -> Iterator[tuple[int, str, bool]]:
    """The strings of a source, each with its line. Those side by side in `ROOT / "a" / "b"` or
    `join(ROOT, "a", "b")` are one, `a/b`, and the last value is true for a part of a path."""
    try:
        todo: list[ast.AST] = [ast.parse(source)]
    except (SyntaxError, ValueError, RecursionError):
        return
    while todo:
        node = todo.pop()
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts: list[ast.expr] = []
            while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                parts.insert(0, node.right)
                node = node.left
            parts.insert(0, node)
        elif isinstance(node, ast.Call) and _last_name(node.func) in _TAKE_PATHS:
            parts = [node.func, *node.args, *(keyword.value for keyword in node.keywords)]
        else:
            text = _text(node)
            if text is None:
                todo.extend(ast.iter_child_nodes(node))
            else:
                yield getattr(node, "lineno", 0), text, False
            continue
        for together, group in itertools.groupby(parts, lambda part: _text(part) is not None):
            if together:
                first, *_ = strings = list(group)
                yield first.lineno, "/".join(_text(part) or "" for part in strings), True
            else:
                todo.extend(group)


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def spellings(names: Iterable[str]) -> set[str]:
    """How a unit uses one of *names*: as a variable or as an attribute."""
    last = {name.rpartition(".")[2] for name in names}
    return last | {f".{name}" for name in last}


def reached(facts: Facts, names: Iterable[str]) -> set[str]:
    """*names*, and the symbols of the file made with one of them."""
    seen = todo = set(names)
    while todo:
        words = spellings(todo)
        todo = {name for name, uses in facts.symbol_uses.items() if uses & words} - seen
        seen = seen | todo
    return seen


def users(facts: Facts, names: Iterable[str]) -> set[str]:
    """The functions of the file that use one of *names*, or a symbol made with one."""
    found = reached(facts, names)
    words = spellings(found)
    return {name for name, uses in facts.function_uses.items() if name in found or uses & words}


def bound_at(statements: Iterable[Statement], line: int) -> frozenset[str] | None:
    """Names bound by the innermost statement that holds *line*; None when it cannot tell."""
    holding = [s for s in statements if s.first <= line <= s.last]
    return min(holding, key=lambda s: s.last - s.first).names if holding else None


def function_at(lines: Iterable[tuple[int, int, str]], line: int) -> str | None:
    """The innermost function that holds *line*; *lines* is `Facts.lines`."""
    holding = [row for row in lines if row[0] <= line <= row[1]]
    return min(holding, key=lambda row: row[1] - row[0])[2] if holding else None


def module_name(path: str) -> str:
    """The module a repository path is imported as: `src/kiro_crew/a/__init__.py` -> `kiro_crew.a`."""
    name = path.removeprefix("src/").removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


def absolute(module: str, level: int, path: str) -> str:
    """The module that `from <dots><module> import` in the file *path* means."""
    if not level:
        return module
    package = module_name(path).split(".")
    if path.endswith("/__init__.py"):
        package.append("")
    base = package[: len(package) - level]
    return ".".join([*base, module] if module else base)
