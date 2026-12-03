"""Find every handler in ``src`` that can catch a hooks refusal, by a scan of the source.

A refusal starts in a function whose own body raises a refusal class (:data:`REFUSALS`)
and travels up through every function that calls a raiser outside a handler able to
catch it. A handler is an ``except`` (or ``except*``) clause naming a class the refusal
is, or a ``with contextlib.suppress(...)`` naming one. A call counts when the raiser is
called, or handed to a call as a value, positionally or by keyword, either branch of a
conditional expression included (``asyncio.to_thread(read_bounded, ...)``,
``functools.partial(merge_user_hook_files, ...)``, ``spawn_argv=sandboxed_spawn_argv``).

A raiser handed to an executor or a task (``pool.submit(f)``, ``loop.run_in_executor(..., f)``,
``asyncio.create_task(f())``, ``asyncio.ensure_future``) surfaces where its future or task
is read back: the first ``.result()``, ``.exception()`` or ``await`` of a name later in
the same function. The handler around that read is the one that meets the refusal.

Every callee is resolved to the module that defines it, so two functions sharing a name
stay apart: a name defined at module level (or nested in a function) in the calling
module, a name imported from another (followed through re-exports and ``*`` imports), an
attribute of an imported module, and ``self.``/``cls.`` methods of the calling module. A
bare name never resolves to a method of a class in the same module. A name the source
resolves to no function in ``src`` (a builtin, a third-party call) is not followed.
``suppress`` imported under another name, and a handler naming a module-level tuple of
exception classes (``except _ERRORS``), are read through.

shortcut: these shapes are not followed, and none of them occurs in ``src`` around a hooks
raiser today: a method called on an object whose type the source does not name
(``client.start()``) resolves only when the method name is defined once in ``src``, or
when every definition of it raises; a raiser kept in a variable (or a ``partial`` of one)
and called later; ``getattr(module, "name")()``; a raiser inside a list or dict
argument; ``ExitStack.enter_context(suppress(...))``; a handler that returns in one branch
and re-raises in another; a narrower handler that re-raises before a wider one that
swallows; and a thread target, whose exception never reaches its starter. Upgrade to a
type- and flow-aware resolver if a hooks reader is ever reached through one of them.

The table in ``test_kiro_hooks_refusal_callers.py`` names every site this scan finds.
"""

from __future__ import annotations

import ast
import collections
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: The refusal classes. A function whose body raises one is where a refusal starts.
REFUSALS = frozenset({"HooksDirUnreadable", "HooksDirStalled", "SandboxHooksDirUnreadable"})
#: The refusal classes and every class above them a handler could name.
CATCHING = frozenset(
    {
        "<bare>",
        "BaseException",
        "Exception",
        "RuntimeError",
        "HooksDirUnreadable",
        "HooksDirStalled",
        "SandboxCeilingUnsealable",
        "SandboxHooksDirUnreadable",
    }
)

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_TRY_NODES = tuple(t for t in (ast.Try, getattr(ast, "TryStar", None)) if t is not None)

#: A function, as ``(module, name)``.
Function = tuple[str, str]


@dataclass(frozen=True)
class Site:
    path: str
    function: str
    callee: str
    handler: str


@dataclass(frozen=True)
class _Use:
    module: str
    function: str
    callee: str
    #: The functions the callee resolves to; several only for an unresolved method name.
    targets: frozenset[Function]
    #: Whether the targets came from the method name alone, not from the source.
    by_name: bool
    handler: str | None

    @property
    def needs_every_target(self) -> bool:
        return self.by_name and len(self.targets) > 1


@dataclass
class _Module:
    """One source file, indexed in a single walk."""

    path: str
    is_package: bool
    #: Every function defined in the module, methods included.
    defined: set[str] = field(default_factory=set)
    #: The functions a bare name can call: those not defined directly in a class body.
    free: set[str] = field(default_factory=set)
    names: dict[str, Function] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)
    #: ``(call, enclosing function, catching handler, hand-off)``. The last is ``None`` for
    #: an ordinary call, and for a hand-off to an executor or a task a one-tuple holding
    #: the handler its work meets.
    calls: list[tuple[ast.Call, str, str | None, tuple[str | None] | None]] = field(
        default_factory=list
    )
    #: Functions whose own body raises a refusal class.
    seeds: set[str] = field(default_factory=set)
    #: Functions holding a handler that names a refusal class.
    class_handlers: set[str] = field(default_factory=set)


def _dotted(expr: ast.expr) -> str:
    """``a.b.c`` for a chain of names, else ``""``."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        owner = _dotted(expr.value)
        return f"{owner}.{expr.attr}" if owner else ""
    return ""


def _values(exprs: tuple[ast.expr, ...]) -> list[ast.expr]:
    """*exprs* with ``*x`` unwrapped and each conditional expression split into its branches."""
    found: list[ast.expr] = []
    pending = list(exprs)
    while pending:
        expr = pending.pop(0)
        if isinstance(expr, ast.Starred):
            pending.insert(0, expr.value)
        elif isinstance(expr, ast.IfExp):
            pending[:0] = [expr.body, expr.orelse]
        else:
            found.append(expr)
    return found


def _last_name(expr: ast.expr) -> str:
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return expr.id if isinstance(expr, ast.Name) else ast.unparse(expr)


#: Calls that hand a callable or coroutine to an executor or a task.
_HANDOFFS = frozenset({"submit", "run_in_executor", "create_task", "ensure_future"})
#: Calls that read a handed-off future back.
_READS = frozenset({"result", "exception"})


@dataclass(frozen=True)
class _Context:
    #: Module-level names bound to a tuple of exception classes, by their last names.
    tuples: dict[str, frozenset[str]]
    #: The local names ``contextlib.suppress`` is imported as.
    suppress: frozenset[str]


def _handler_types(handler: ast.ExceptHandler, context: _Context | None = None) -> set[str]:
    if handler.type is None:
        return {"<bare>"}
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = {_last_name(n) for n in nodes}
    if context is not None:
        for name in list(names):
            names |= context.tuples.get(name, frozenset())
    return names


def _suppressed(item: ast.withitem, context: _Context | None = None) -> set[str]:
    call = item.context_expr
    suppress = context.suppress if context is not None else frozenset({"suppress"})
    if not (isinstance(call, ast.Call) and _last_name(call.func) in suppress):
        return set()
    return {_last_name(arg) for arg in call.args}


def _raised_name(node: ast.Raise) -> str:
    raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
    return _last_name(raised) if raised is not None else ""


def _passes_the_refusal_on(handler: ast.ExceptHandler) -> bool:
    """Whether *handler* re-raises, or raises a refusal class, as its last statement.

    Such a handler is no stop: the refusal travels on to whoever called the function. A
    handler that raises another class (``PathResolutionStalled``) has turned the refusal
    into that class's contract, and is a site of its own.
    """
    last = handler.body[-1] if handler.body else None
    if not isinstance(last, ast.Raise):
        return False
    return last.exc is None or _raised_name(last) in REFUSALS


def _stop(node: ast.AST, child: ast.AST, context: _Context) -> str | None:
    """The handler *node* puts around *child* that stops a refusal, if any."""
    if isinstance(node, _TRY_NODES) and child in node.body:  # type: ignore[attr-defined]
        for each in node.handlers:  # type: ignore[attr-defined]
            if _handler_types(each, context) & CATCHING:
                if _passes_the_refusal_on(each):
                    return None
                return "/".join(sorted(_handler_types(each)))
    if isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            if _suppressed(item, context) & CATCHING:
                return "suppress:" + "/".join(sorted(_suppressed(item, context)))
    return None


def _context(tree: ast.Module) -> _Context:
    tuples: dict[str, frozenset[str]] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Tuple)
            and all(isinstance(e, (ast.Name, ast.Attribute)) for e in node.value.elts)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    tuples[target.id] = frozenset(_last_name(e) for e in node.value.elts)
    suppress = {"suppress"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "contextlib":
            suppress |= {a.asname or a.name for a in node.names if a.name == "suppress"}
    return _Context(tuples, frozenset(suppress))


def _is_read(node: ast.AST) -> bool:
    """Whether *node* reads a handed-off future or task back."""
    if isinstance(node, ast.Await):
        return not isinstance(node.value, ast.Call)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _READS
    )


def _index(module: str, path: Path, tree: ast.Module, known: set[str]) -> _Module:
    found = _Module(path.as_posix(), path.name == "__init__.py")
    package = module.split(".") if found.is_package else module.split(".")[:-1]
    context = _context(tree)
    #: Per function body, ``(line, handler)`` of every read-back, and its hand-offs.
    reads: dict[int, list[tuple[int, str | None]]] = collections.defaultdict(list)
    handoffs: list[tuple[int, ast.Call, str, str | None]] = []
    #: Coroutine calls handed to a task: they run where the task is read back.
    handed: set[int] = set()

    def visit(
        node: ast.AST, function: str, handler: str | None, scope: int, in_class: bool
    ) -> None:
        if isinstance(node, _FUNCTIONS):
            found.defined.add(node.name)
            if not in_class:
                found.free.add(node.name)
            function, handler, scope = node.name, None, id(node)
        elif isinstance(node, ast.Call):
            if _last_name(node.func) in _HANDOFFS:
                handoffs.append((scope, node, function, handler))
                handed.update(id(a) for a in node.args if isinstance(a, ast.Call))
            elif id(node) not in handed:
                found.calls.append((node, function, handler, None))
        elif isinstance(node, ast.Raise) and node.exc is not None:
            if _raised_name(node) in REFUSALS:
                found.seeds.add(function)
        elif isinstance(node, ast.ExceptHandler) and _handler_types(node, context) & REFUSALS:
            found.class_handlers.add(function)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - (node.level - 1)]
                base = ".".join([*anchor, base] if base else anchor)
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name == "*":
                    found.stars.append(base)
                elif f"{base}.{alias.name}" in known:
                    found.modules[local] = f"{base}.{alias.name}"
                else:
                    found.names[local] = (base, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found.modules[alias.asname or alias.name] = alias.name
        if _is_read(node):
            reads[scope].append((getattr(node, "lineno", 0), handler))
        child_in_class = isinstance(node, ast.ClassDef)
        for child in ast.iter_child_nodes(node):
            # The innermost handler around a call is the one that meets the refusal.
            visit(child, function, _stop(node, child, context) or handler, scope, child_in_class)

    visit(tree, "<module>", None, id(tree), False)
    for scope, call, function, handler in handoffs:
        later = sorted(r for r in reads[scope] if r[0] >= call.lineno)
        # Read back later: it meets that read's handler. Never read back: it runs here.
        found.calls.append((call, function, handler, (later[0][1] if later else handler,)))
    return found


class Scan:
    """The scan of one source tree (``<root>/src``)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        src = root / "src"
        trees = {}
        for path in sorted(src.rglob("*.py")):
            if "_tests" in path.parts or path.name.startswith("test_"):
                continue
            parts = list(path.relative_to(src).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            trees[".".join(parts)] = (path, ast.parse(path.read_text(encoding="utf-8")))
        known = set(trees)
        self.modules = {
            module: _index(module, path.relative_to(root), tree, known)
            for module, (path, tree) in trees.items()
        }

    @cached_property
    def _defined_by_name(self) -> dict[str, frozenset[Function]]:
        found: dict[str, set[Function]] = collections.defaultdict(set)
        for module, indexed in self.modules.items():
            for name in indexed.defined:
                found[name].add((module, name))
        return {name: frozenset(each) for name, each in found.items()}

    def _defining(self, module: str, name: str, hops: int = 0) -> Function | None:
        """Where *name* as *module* sees it is defined, following re-exports."""
        indexed = self.modules.get(module)
        if indexed is None or hops > 8:
            return None
        if name in indexed.free:
            return (module, name)
        if name in indexed.names:
            return self._defining(*indexed.names[name], hops + 1)
        for star in indexed.stars:
            found = self._defining(star, name, hops + 1)
            if found is not None:
                return found
        return None

    def _resolve(self, module: str, expr: ast.expr) -> tuple[frozenset[Function], bool]:
        """What *expr*, named in *module*, refers to, and whether only by its name."""
        if isinstance(expr, ast.Name):
            found = self._defining(module, expr.id)
            return (frozenset({found}) if found else frozenset()), False
        if not isinstance(expr, ast.Attribute):
            return frozenset(), False
        owner = _dotted(expr.value)
        indexed = self.modules[module]
        target = indexed.modules.get(owner) or (owner if owner in self.modules else None)
        if target is not None:
            found = self._defining(target, expr.attr)
            return (frozenset({found}) if found else frozenset()), False
        if owner in ("self", "cls") and expr.attr in indexed.defined:
            return frozenset({(module, expr.attr)}), False
        return self._defined_by_name.get(expr.attr, frozenset()), True

    @cached_property
    def uses(self) -> tuple[_Use, ...]:
        found: list[_Use] = []
        for module, indexed in self.modules.items():
            for call, function, handler, handoff in indexed.calls:
                values = [call.func, *call.args, *(k.value for k in call.keywords)]
                if handoff is not None:
                    # What a hand-off runs meets the handler around its read-back.
                    values, handler = values[1:], handoff[0]
                for named in _values(tuple(values)):
                    if isinstance(named, ast.Call) and handoff is not None:
                        named = named.func  # create_task(f()) hands f's coroutine off
                    targets, by_name = self._resolve(module, named)
                    if targets:
                        callee = _last_name(named)
                        found.append(_Use(module, function, callee, targets, by_name, handler))
        return tuple(found)

    @cached_property
    def raisers(self) -> frozenset[Function]:
        """Every function a refusal can leave. A by-name call counts when every target raises."""
        uses = [use for use in self.uses if use.handler is None]
        callers: dict[Function, list[int]] = collections.defaultdict(list)
        for index, use in enumerate(uses):
            for target in use.targets:
                callers[target].append(index)
        unmet = {i: len(use.targets) for i, use in enumerate(uses) if use.needs_every_target}
        raisers = {(m, f) for m, indexed in self.modules.items() for f in indexed.seeds}
        pending = list(raisers)
        while pending:
            for index in callers.get(pending.pop(), ()):
                if index in unmet:
                    unmet[index] -= 1
                    if unmet[index]:
                        continue
                caller = (uses[index].module, uses[index].function)
                if caller not in raisers:
                    raisers.add(caller)
                    pending.append(caller)
        return frozenset(raisers)

    def catching_sites(self) -> set[Site]:
        """Every handler a refusal can reach, as a :class:`Site`."""
        raisers = self.raisers
        return {
            Site(self.modules[use.module].path, use.function, use.callee, use.handler)
            for use in self.uses
            if use.handler is not None
            and (use.targets <= raisers if use.needs_every_target else bool(use.targets & raisers))
        }

    def class_handlers(self) -> set[tuple[str, str]]:
        """``(path, function)`` of every handler that names a hooks refusal class."""
        return {
            (indexed.path, function)
            for indexed in self.modules.values()
            for function in indexed.class_handlers
        }


def repository_scan() -> Scan:
    """A fresh scan of the repository's ``src``, never cached.

    The scan holds every parsed module of ``src``, gigabytes of AST. The rootdir
    conftest's ``release_tree_scan_memos`` empties only the caches a ``tree_scan``
    group's own test module defines, so a cache here would keep the scan alive for the
    rest of the xdist worker. The caller keeps it for as long as it reads it.
    """
    return Scan(REPO)
