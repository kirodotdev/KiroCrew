"""Static AST validation for dynamic-workflow scripts (GATE group B, static half).

A workflow script is LLM-authored code, so before the runner ``exec``s it we
statically reject the dangerous constructs and enforce the authoring shape:

* ``import`` / ``from ... import``            — B1 (no arbitrary modules; this also
                                                 blocks importing ``time``/``random``/
                                                 ``uuid`` → the static half of B3)
* references to ``eval``/``exec``/``compile``/``open``/``__import__``/...  — B1
* dunder attribute or name access (``().__class__``, ``__builtins__``)     — B2
* a pure-literal ``META`` dict + an ``async def workflow(ctx)`` entrypoint
* a script-size ceiling

This is only the *static* half of the sandbox. The runner provides the second
half: it ``exec``s the script with a restricted ``__builtins__`` containing only
``SAFE_BUILTINS`` (plus ``ctx``), which is what actually makes ``time``/``random``/
``uuid`` unreachable at run time (the dynamic half of B3) and blocks filesystem/
socket egress (B7).

Spec: ``docs/system-specs/modules/workflows.md``. Never relax a check here without
a matching update to the invariant tests (GATE group B in
``docs/system-specs/modules/workflows.md``).
"""

from __future__ import annotations

import ast
import re
import string
import symtable
from dataclasses import dataclass, field
from typing import Any

# Max workflow script size in bytes — the value the workflows spec states.
MAX_SCRIPT_BYTES = 262144

# The ONLY builtins a workflow script may use. Anything else callable must come
# from ``ctx`` or be defined in the script itself. The runner builds its
# restricted ``__builtins__`` from exactly this set.
# Exception types a workflow may reference in ``try/except`` / ``raise``. These are
# pure class objects — they grant no capability (no I/O, import, or introspection),
# so exposing them is safe, and ``try/except Exception`` is normal, harmless code a
# model naturally writes. Without these, a script using them dies at runtime with
# ``NameError: name 'Exception' is not defined`` (the sandbox's __builtins__ omits
# them). Keep this list to value/error builtins only — never callables that touch
# the host (those stay in FORBIDDEN_NAMES / are simply absent).
SAFE_EXCEPTIONS = frozenset(
    {
        "Exception",
        "BaseException",
        "ValueError",
        "TypeError",
        "KeyError",
        "IndexError",
        "RuntimeError",
        "StopIteration",
        "StopAsyncIteration",
        "ArithmeticError",
        "ZeroDivisionError",
        "AttributeError",
        "LookupError",
        "AssertionError",
        "NotImplementedError",
        "OverflowError",
        "RecursionError",
        "TimeoutError",
    }
)

SAFE_BUILTINS = frozenset(
    {
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "enumerate",
        "filter",
        "float",
        "frozenset",
        "int",
        "isinstance",
        "issubclass",
        "len",
        "list",
        "map",
        "max",
        "min",
        "range",
        "repr",
        "reversed",
        "round",
        "set",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
    }
    | SAFE_EXCEPTIONS
)

# Names that must never be referenced — escape vectors and introspection hooks.
FORBIDDEN_NAMES = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "__import__",
        "__builtins__",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "breakpoint",
        "memoryview",
        "classmethod",
        "staticmethod",
        "super",
        "type",
    }
)

# Modules that especially must not be imported: determinism (B3) and egress (B7).
# All imports are rejected regardless; this set only sharpens the error message.
DETERMINISM_MODULES = frozenset({"time", "random", "uuid", "datetime", "secrets", "os"})

# Introspection attributes that are neither dunders nor underscore-prefixed, so
# the dunder/private rules below miss them, yet each hands back the frame /
# globals / builtins chain that reaches ``__import__`` and the real builtins:
#   gen.gi_frame.f_back.f_builtins["__import__"]
# Blocked by exact name wherever they appear in the tree (``_Validator`` walks
# helper bodies too), so no amount of aliasing or indirection gets past them.
#
# Unlike the ``.format`` refusal (monotone) and the private-``_`` rule
# (structural), this one is an ENUMERATION that the runtime layer does not back
# up: ``f_back.f_builtins`` hands back the runner's real builtins, which
# ``build_safe_globals`` never gets to curate. Completeness is load-bearing --
# re-audit this set on every Python version bump, because a newly added frame
# or generator introspection alias would be a silent bypass.
FORBIDDEN_ATTRS = frozenset(
    {
        # generator / coroutine / async-generator introspection
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "gi_running",
        "cr_frame",
        "cr_code",
        "cr_await",
        "cr_running",
        "cr_origin",
        "ag_frame",
        "ag_code",
        "ag_await",
        "ag_running",
        # frame object
        "f_back",
        "f_globals",
        "f_builtins",
        "f_locals",
        "f_code",
        "f_trace",
        # traceback object
        "tb_frame",
        "tb_next",
        # function object (py2-era aliases still resolve on some builds)
        "func_globals",
        "func_code",
        "func_builtins",
        # class hierarchy walk: ``dict.mro()[1]`` is ``object``, the root every
        # subclass-enumeration escape starts from
        "mro",
        # coroutine / generator manual drivers. The script runs inside the
        # gateway's own event loop, so it cannot ``await`` and then inspect, but
        # it CAN step a coroutine by hand: ``coro.send(None)`` (or ``.throw(...)``)
        # drives it to its first ``await`` and HANDS BACK the pending
        # ``asyncio.Future`` it suspended on — a live handle to the loop's own
        # machinery that no ``ctx`` surface is meant to expose. ``cr_await`` /
        # ``gi_yieldfrom`` above are the other spellings of the same reach and are
        # already blocked; these are the driver half.
        "send",
        "throw",
        # ``Future``/``Task`` -> event loop. Given any pending future (e.g. from a
        # hand-driven coroutine above), ``fut.get_loop()`` returns the gateway's
        # real running loop. ``_loop`` is already covered by the private-``_`` rule;
        # ``get_loop`` is the public accessor and the last step before the loop's
        # own capabilities become reachable.
        "get_loop",
        # event-loop capabilities that run work OUTSIDE the script sandbox. If a
        # loop handle is ever reached (the two names above are the known path, but
        # completeness is load-bearing), these spawn processes or run arbitrary
        # callables in the gateway's identity. Denied by name as defence in depth.
        "subprocess_shell",
        "subprocess_exec",
        "run_in_executor",
    }
)
# NOTE: this denylist closes the demonstrated reach (driver -> future -> loop ->
# process/executor) at two independent points, and no legitimate workflow script
# references these names (``ctx`` exposes ``send_slack``/``send_message``, never a
# bare ``send``; agent results are plain data). It is defence in depth, not a
# complete boundary: a static name list over public APIs can never be proven
# exhaustive (see the FORBIDDEN_ATTRS comment above). The complete fix is to run
# the script out-of-process in a sandboxed worker so ``exec`` never runs
# attacker-authored source inside the gateway at all; that redesign is tracked
# separately and is out of scope for this hardening change.


# ``str.format`` / ``str.format_map`` interpret their template at RUNTIME, so the
# traversal need not exist as any literal the AST can see. Folding closes one
# spelling at a time and every spelling left open is a silent escape:
#
#     left = "{0."; right = "_session_key}"; (left + right).format(ctx)
#     "".join(["{0.", "__class__}"]).format(ctx)
#     (left + right).format_map({"c": ctx})
#
# — none of which is a foldable literal-only subtree. Constant tracking would
# have to chase assignment, join, slicing, arithmetic and values read from
# ``ctx``; the grammar is open-ended, and each miss is a bypass. So the CALL is
# refused instead, which is monotone: with no runtime template interpreter
# reachable, there is nothing for an assembled traversal to be fed to.
#
# f-strings are the replacement and lose nothing, because their fields are real
# AST — ``f"{ctx._session_key}"`` is already caught by ``visit_Attribute``. The
# literal scan below stays as defence in depth for a template that is written
# out in full.
FORBIDDEN_CALL_ATTRS = frozenset({"format", "format_map"})


def _attr_reason(attr: str) -> str | None:
    """Why *attr* may not be accessed, or None if it is allowed.

    One predicate shared by attribute-node checks and the format-string scan so
    a name blocked as ``x.__class__`` is blocked identically inside a
    ``"{0.__class__}".format(x)`` field — the two must never diverge.
    """
    if _is_dunder(attr):
        return f"dunder attribute access '.{attr}' is not allowed"
    if attr.startswith("_"):
        # Single-underscore is the private-API convention; a workflow reaching
        # ``ctx._ports`` (directly or via a helper that forwards ctx) is grabbing
        # host internals the public surface deliberately withholds.
        return f"private attribute access '.{attr}' is not allowed"
    if attr in FORBIDDEN_CALL_ATTRS:
        return (
            f"'.{attr}' is not allowed: its template is interpreted at run time, "
            "where a traversal can be assembled from parts no static check can "
            "resolve — use an f-string, whose fields are visible to this validator"
        )
    if attr in FORBIDDEN_ATTRS:
        return f"introspection attribute access '.{attr}' is not allowed"
    return None


_MAX_FORMAT_RECURSION = 5


# A deeply nested expression (a 1000-term ``+`` chain, nested calls, ...) can
# exhaust the C stack inside ``ast.parse`` or any of the recursive tree walks
# below. ``validate`` promises never to raise on a hostile script, and the
# workflow HTTP API would turn a leaked ``RecursionError`` into a 500, so such a
# script is rejected with this reason instead. A right-recursive chain (``-``,
# ``not``, ``lambda:``, ``x if y else z``, ``**``, ``elif`` arms) overflows the
# parser's own stack, which it reports as ``MemoryError``: the same answer.
_TOO_DEEP_ERROR = "expression nesting is too deep to validate"


def _format_field_reasons(value: str, *, _depth: int = 0) -> list[str]:
    """Reasons a str literal is a ``str.format`` traversal escape, if any.

    ``"{0.__class__.__mro__}".format(ctx)`` never appears as an ``Attribute``
    node — the traversal lives inside the string literal and only ``.format`` /
    ``.format_map`` (both plain, allowed method names) trigger it — so the AST
    walk cannot see it. Parse each replacement field's attribute components and
    apply the same ``_attr_reason`` predicate; recurse into nested fields inside
    a format spec (``"{0:{1.__class__}}"``). A string that is not a valid format
    string would raise at run time rather than escape, so it is left alone.

    Depth is bounded to prevent a recursion bomb (deeply nested format specs)
    from crashing the validator with ``RecursionError``.
    """
    if _depth > _MAX_FORMAT_RECURSION:
        return ["format string nesting exceeds maximum depth"]
    reasons: list[str] = []
    try:
        parsed = list(string.Formatter().parse(value))
    except (ValueError, RecursionError):
        return reasons
    for _literal, field_name, format_spec, _conversion in parsed:
        if field_name:
            # field_name := arg_name ("." attr | "[" index "]")* ; pull the
            # ``.attr`` components (indices cannot name an attribute).
            for attr in re.findall(r"\.([A-Za-z_][A-Za-z0-9_]*)", field_name):
                reason = _attr_reason(attr)
                if reason is not None:
                    reasons.append(reason)
        if format_spec:
            reasons.extend(_format_field_reasons(format_spec, _depth=_depth + 1))
    return reasons


ENTRYPOINT = "workflow"
META_NAME = "META"

# ``ctx`` methods that are SYNCHRONOUS (return a context manager, not an awaitable)
# and MUST NOT be awaited. Awaiting them raises ``TypeError: object ... can't be
# used in 'await' expression`` at run time — a whole class of authoring bug the AST
# sandbox otherwise waves through (``await ctx.phase(...)`` is structurally legal).
# These methods return a stateless context manager, so ``with ctx.phase(...):``
# is purely cosmetic grouping and is explicitly supported.
SYNC_CTX_METHODS = frozenset({"phase", "log", "nudge"})

# ``ctx`` methods that return a context manager and may legally be used in a
# ``with`` statement. Any ctx method NOT in this set used with ``with`` is rejected.
CTX_CONTEXT_MANAGER_METHODS = frozenset({"phase", "log", "nudge"})

# ``ctx`` methods whose result may legitimately be ``None`` (an agent that died or
# whose output failed schema validation returns None; a failed ``parallel`` thunk
# resolves to None). Directly subscripting / ``.get()``-ing / attribute-accessing
# the awaited result without a None-guard is the ``'NoneType' object has no
# attribute 'get'`` / ``not subscriptable`` class of runtime crash.
NULLABLE_CTX_METHODS = frozenset({"agent", "parallel", "pipeline", "workflow", "approve"})

# The ctx surface implemented directly on the run context with NO host wiring
# required — always available in every runtime. Everything else (``nudge``,
# ``approve``, ``send_slack``, ``send_message``, ``cron``, ``memory``, ``learn``,
# ``knowledge``, and the M5 ``workflow``) needs a host-wired port and is only
# legal when the executing runner actually wires it: the runner passes its
# wired-port names to ``check_ctx_surface`` at run time (enforcement layer), so
# a script referencing an unwired primitive fails validation with a clear error
# instead of crashing mid-run with ``RuntimeError("... no ... port wired")``.
CORE_CTX_SURFACE = frozenset(
    {
        "agent",
        "parallel",
        "pipeline",
        "phase",
        "log",
        "budget",
        "args",
        "now",
        "owner_dm",
        "agent_results",
    }
)


def _budget_ctx_attributes(tree: ast.Module, source: str) -> list[ast.Attribute]:
    """Find context attributes without treating a helper's own ``ctx`` as the run."""
    entry = next(
        (
            n
            for n in tree.body
            if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == ENTRYPOINT
        ),
        None,
    )
    if entry is None:
        return []
    params = entry.args.posonlyargs + entry.args.args
    if not params:
        return []
    ctx_name = params[0].arg
    attributes: list[ast.Attribute] = []
    scopes: dict[tuple[str, int], symtable.SymbolTable] = {}

    def _collect_scopes(table: symtable.SymbolTable) -> None:
        scopes[(table.get_name(), table.get_lineno())] = table
        for child in table.get_children():
            _collect_scopes(child)

    try:
        _collect_scopes(symtable.symtable(source, "<workflow>", "exec"))
    except (SyntaxError, ValueError):
        return []  # Invalid scope declarations cannot execute.

    def _shadows(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> bool:
        if not isinstance(node, ast.Lambda):
            # Python decides local bindings for the whole function, including
            # exception/loop targets, but excludes global/nonlocal declarations.
            table = scopes.get((node.name, node.lineno))
            if table is not None and ctx_name in table.get_identifiers():
                symbol = table.lookup(ctx_name)
                # This budget-only authoring aid follows lexical context bindings.
                # Globals are ambiguous; the runtime property protects real ctx.
                return symbol.is_local() or symbol.is_global()
        args = node.args
        params = list(args.args) + list(args.posonlyargs) + list(args.kwonlyargs)
        if args.vararg is not None:
            params.append(args.vararg)
        if args.kwarg is not None:
            params.append(args.kwarg)
        return any(a.arg == ctx_name for a in params)

    def _walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if _shadows(child):
                    continue  # ctx is rebound inside — not the workflow context
            if (
                isinstance(child, ast.Attribute)
                and isinstance(child.value, ast.Name)
                and child.value.id == ctx_name
            ):
                attributes.append(child)
            _walk(child)

    _walk(entry)
    return attributes


def check_ctx_surface(source: str, available: "frozenset[str] | set[str]") -> list[str]:
    """Return an error per reference to an unavailable attribute on the WORKFLOW
    CONTEXT parameter — SCOPE-AWARE: a shadowed ``ctx`` name is not the context.

    The host-aware half of the advertised-but-unwired guard: static ``validate``
    cannot know which ports a given runtime wires, so the runner calls this at
    the exec boundary with ``CORE_CTX_SURFACE | <its wired port names>``. Only
    references bound to the ``workflow`` entrypoint's context parameter are
    checked; a helper whose OWN parameter or local happens to share the name
    (e.g. ``def read(ctx): return ctx.get("key")`` called with a dict) is out of
    scope — flagging it would retroactively reject already-valid scripts.
    Helpers that receive the REAL context are under-enforced by design: their
    misuse still fails at run time with the explicit unwired-port RuntimeError.
    A syntactically invalid source returns ``[]`` — ``validate`` rejects it.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    entry = next(
        (
            n
            for n in tree.body
            if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == ENTRYPOINT
        ),
        None,
    )
    if entry is None:
        return []
    # ``def workflow(ctx, /)`` keeps the context in ``posonlyargs``, which
    # ``_check_entrypoint`` already accepts, so the port check reads it there too.
    entry_params = entry.args.posonlyargs + entry.args.args
    if not entry_params:
        return []
    ctx_name = entry_params[0].arg
    errors: list[str] = []
    seen: set[tuple[str, int]] = set()

    def _shadows(node: ast.AST) -> bool:
        """True when *node* (a function/lambda) rebinds ``ctx_name``."""
        args = node.args  # type: ignore[attr-defined]
        params = list(args.args) + list(args.posonlyargs) + list(args.kwonlyargs)
        if args.vararg is not None:
            params.append(args.vararg)
        if args.kwarg is not None:
            params.append(args.kwarg)
        return any(a.arg == ctx_name for a in params)

    def _walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if _shadows(child):
                    continue  # ctx is rebound inside — not the workflow context
                _walk(child)
                continue
            if (
                isinstance(child, ast.Attribute)
                and isinstance(child.value, ast.Name)
                and child.value.id == ctx_name
                and child.attr not in available
            ):
                key = (child.attr, child.lineno)
                if key not in seen:
                    seen.add(key)
                    errors.append(
                        f"line {child.lineno}: ctx.{child.attr} is not available in this "
                        f"runtime (no wired port) — available ctx surface: "
                        f"{', '.join(sorted(available))}"
                    )
            _walk(child)

    _walk(entry)
    return errors


@dataclass
class ValidationResult:
    """Outcome of validating a workflow script.

    ``ok`` is True only when ``errors`` is empty. ``meta`` is the extracted
    ``META`` dict when present and pure-literal, else None.
    """

    ok: bool
    errors: list[str] = field(default_factory=list)
    meta: dict[str, Any] | None = None
    # The subset of ``errors`` that only stops a run: compile-stage errors and
    # module-level ``class`` statements. A run refuses them like any error; a
    # save path keeps saving such a script, as it did before ``validate``
    # reported them, and returns them as warnings.
    compile_errors: list[str] = field(default_factory=list)

    @property
    def save_errors(self) -> list[str]:
        """The errors a save path refuses: every error but a compile-stage one."""
        return [error for error in self.errors if error not in self.compile_errors]


def _is_dunder(name: str) -> bool:
    return len(name) >= 5 and name.startswith("__") and name.endswith("__")


def _try_fold_str_binop(node: ast.BinOp) -> str | None:
    """Try to constant-fold a string concatenation BinOp tree.

    Returns the combined string if ALL leaves are str constants joined by ``+``,
    or None if any leaf is a non-constant expression (runtime value that cannot
    be evaluated statically). This lets the validator catch split-literal
    bypasses like ``"{" + "0._session_key}"`` where each half is individually
    harmless but the result is a dangerous format string.
    """
    if isinstance(node.op, ast.Add):
        left = _fold_str_operand(node.left)
        right = _fold_str_operand(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _fold_str_operand(node: ast.expr) -> str | None:
    """Resolve a node to a string if it is a str constant or a tree of str
    constants joined by ``+``; otherwise return None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _fold_str_operand(node.left)
        right = _fold_str_operand(node.right)
        if left is not None and right is not None:
            return left + right
    return None


class _Validator(ast.NodeVisitor):
    """Walks the whole tree (including helper defs) collecting violations."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802 (ast.NodeVisitor API)
        hit = next(
            (a.name for a in node.names if a.name.split(".")[0] in DETERMINISM_MODULES), None
        )
        if hit is not None:
            self.errors.append(
                f"line {node.lineno}: 'import {hit}' is not allowed "
                "(no imports; determinism/egress)"
            )
        else:
            self.errors.append(f"line {node.lineno}: 'import' is not allowed in workflow scripts")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802 (ast.NodeVisitor API)
        self.errors.append(
            f"line {node.lineno}: 'from ... import' is not allowed in workflow scripts"
        )

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802 (ast.NodeVisitor API)
        reason = _attr_reason(node.attr)
        if reason is not None:
            self.errors.append(f"line {node.lineno}: {reason}")
        self.generic_visit(node)

    def visit_MatchClass(self, node: ast.MatchClass) -> None:  # noqa: N802 (ast.NodeVisitor API)
        # ``case C(__class__=c)`` makes CPython run ``getattr(subject, "__class__")``,
        # but the name is a plain str in ``kwd_attrs``, never an Attribute node, so
        # visit_Attribute cannot see it. Apply the same predicate here.
        for attr in node.kwd_attrs:
            reason = _attr_reason(attr)
            if reason is not None:
                self.errors.append(f"line {node.lineno}: {reason} (in a match pattern)")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:  # noqa: N802 (ast.NodeVisitor API)
        # ``str.format`` / ``format_map`` traversal hides the attribute walk
        # inside a string literal, out of reach of visit_Attribute. Scan the
        # literal's format fields with the same predicate. Checking every str
        # constant (not only those we can prove reach ``.format``) is deliberate:
        # a literal that spells out an introspection traversal has no legitimate
        # use, and tying the check to call-site analysis would reopen the gap.
        if isinstance(node.value, str):
            for reason in _format_field_reasons(node.value):
                self.errors.append(f"line {node.lineno}: {reason} (in a format string)")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:  # noqa: N802 (ast.NodeVisitor API)
        # String concatenation (``"{" + "0._session_key}"``) produces two
        # separate Constant nodes that individually look harmless but whose
        # combined result is a dangerous format string. Resolve the full value
        # at compile time (only when ALL leaves are str constants — runtime
        # expressions are out of reach for static analysis) and re-validate.
        if isinstance(node.op, ast.Add):
            combined = _try_fold_str_binop(node)
            if combined is not None:
                for reason in _format_field_reasons(combined):
                    self.errors.append(
                        f"line {node.lineno}: {reason} " f"(in a concatenated format string)"
                    )
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802 (ast.NodeVisitor API)
        if node.id in FORBIDDEN_NAMES or _is_dunder(node.id):
            self.errors.append(f"line {node.lineno}: use of '{node.id}' is not allowed")
        self.generic_visit(node)


# Names the runner injects into the script's globals besides SAFE_BUILTINS.
# ``ctx`` is the workflow context; ``args`` is NOT a global (it's ``ctx.args``),
# so it is intentionally absent here.
_INJECTED_GLOBALS = frozenset({"ctx"})


def _check_undefined_names(source: str, errors: list[str]) -> None:
    """Flag free names that would raise ``NameError`` at runtime (B3 runtime half,
    caught statically). ``validate`` is otherwise AST-only and cannot see that e.g.
    ``Exception`` or ``json`` is undefined in the sandbox namespace — so an agent
    script using one passes static checks then dies at run time. This resolves the
    script's scopes with ``symtable`` and reports any referenced global that is not
    a safe builtin, not ``ctx``, and not bound at module level (a helper def/assign).

    Conservative by design: only names the symbol table marks as *referenced
    globals* and *not assigned/imported anywhere* are flagged, so legitimate
    module-level helpers and locals never trip it.
    """
    try:
        top = symtable.symtable(source, "<workflow>", "exec")
    except (SyntaxError, ValueError):
        return  # syntax errors already reported by the AST parse path

    # Names bound at module level (defs, assignments) are legal references from
    # nested scopes — collect them so helper functions don't get flagged.
    # ``is_declared_global`` also catches names bound in the module namespace at
    # runtime but not flagged ``is_assigned`` on the top table: a walrus (``:=``)
    # target inside a module-level comprehension (PEP 572 binds it in the
    # enclosing scope) or a ``global`` name assigned from a nested def. The script
    # runs fine, so these must not be reported as undefined.
    module_bound = {
        s.get_name()
        for s in top.get_symbols()
        if s.is_assigned() or s.is_imported() or s.is_namespace() or s.is_declared_global()
    }
    # Only SAFE_BUILTINS are actually available at runtime (the sandbox strips the
    # rest of __builtins__), plus ctx and any module-level helper the script defines.
    allowed = SAFE_BUILTINS | _INJECTED_GLOBALS | module_bound

    flagged: set[str] = set()

    def _scan(table: "symtable.SymbolTable") -> None:
        for sym in table.get_symbols():
            name = sym.get_name()
            if (
                sym.is_referenced()
                and sym.is_global()
                and not sym.is_assigned()
                and name not in allowed
                and not _is_dunder(name)
                and name not in FORBIDDEN_NAMES  # already reported elsewhere
                and name not in flagged
            ):
                flagged.add(name)
        for child in table.get_children():
            _scan(child)

    _scan(top)
    for name in sorted(flagged):
        errors.append(
            f"undefined name '{name}' — not available in the workflow sandbox "
            f"(only ctx, safe builtins, and module-level helpers are; no imports)"
        )


def _class_statement_errors(tree: ast.Module) -> list[str]:
    """One error per module-level ``class`` statement, in source order.

    A ``class`` statement compiles, and building the class at run time calls the
    ``__build_class__`` builtin, which is not in ``SAFE_BUILTINS``. At module level
    the statement always runs, so such a script passes every other check and then
    raises ``NameError`` at ``exec``. One inside a function or a branch fails only
    when that path runs, and is not reported.
    """
    return [
        f"class statement '{node.name}' at line {node.lineno} — not available in the "
        f"workflow sandbox (it cannot build a class; use a dict or a function)"
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    ]


def _is_ctx_call(node: ast.AST, methods: frozenset[str]) -> str | None:
    """If ``node`` is a call ``ctx.<m>(...)`` with ``<m>`` in ``methods``, return
    the method name; else None. Spots DSL-contract misuse structurally."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "ctx"
        and func.attr in methods
    ):
        return func.attr
    return None


class _DslContractVisitor(ast.NodeVisitor):
    """Catches two DSL-contract violations the sandbox otherwise permits — both
    real failure modes in LLM-authored scripts:

    * ``await ctx.phase(...)`` / ``await ctx.log(...)`` — awaiting a SYNC ctx method
      (returns None) → ``TypeError: ... can't be used in 'await' expression``.
    * ``(await ctx.agent(...))[...]`` / ``.get(...)`` / ``.attr`` — dereferencing an
      awaited nullable-result directly, with no None-guard → ``'NoneType' object
      has no attribute 'get'`` / ``not subscriptable`` when the agent returns None.

    Both are structurally legal Python, so ``_Validator`` (security) and
    ``_check_undefined_names`` (name resolution) never flag them; only a contract-
    aware pass does. A dedicated type checker (mypy) would also catch them, but it
    is not importable in the runner's sandboxed runtime — so this deterministic AST
    lint is the enforceable gate, run at authoring time so bad scripts regenerate.
    """

    def __init__(self) -> None:
        self.errors: list[str] = []

    def visit_Await(self, node: ast.Await) -> None:  # noqa: N802 (ast.NodeVisitor API)
        sync = _is_ctx_call(node.value, SYNC_CTX_METHODS)
        if sync is not None:
            self.errors.append(
                f"line {node.lineno}: 'await ctx.{sync}(...)' is invalid — ctx.{sync}() "
                f"is synchronous (returns None); call it without 'await'"
            )
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:  # noqa: N802 (ast.NodeVisitor API)
        """Reject ``with ctx.<method>(...):`` for methods that are NOT context managers."""
        for item in node.items:
            # All known ctx methods — reject if not in the CM-safe set.
            all_ctx_methods = SYNC_CTX_METHODS | NULLABLE_CTX_METHODS
            method = _is_ctx_call(item.context_expr, all_ctx_methods)
            if method is not None and method not in CTX_CONTEXT_MANAGER_METHODS:
                self.errors.append(
                    f"line {node.lineno}: 'with ctx.{method}(...)' is invalid — "
                    f"ctx.{method}() is async and does not support the context manager "
                    f"protocol; use 'result = await ctx.{method}(...)' instead"
                )
        self.generic_visit(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:  # noqa: N802 (ast.NodeVisitor API)
        """Reject ``async with ctx.<method>(...):`` — no ctx methods are async CMs."""
        for item in node.items:
            all_ctx_methods = SYNC_CTX_METHODS | NULLABLE_CTX_METHODS
            method = _is_ctx_call(item.context_expr, all_ctx_methods)
            if method is not None:
                self.errors.append(
                    f"line {node.lineno}: 'async with ctx.{method}(...)' is invalid — "
                    f"no ctx methods support async context manager protocol"
                )
        self.generic_visit(node)

    def _flag_unguarded(self, inner: ast.AST, lineno: int, how: str) -> None:
        # ``inner`` is the expression being dereferenced. Flag when it is an
        # ``await ctx.<nullable>(...)`` directly (the result may be None). Binding
        # to a variable first (``r = await ctx.agent(...); if r: r.get(...)``) is
        # the correct pattern and is intentionally NOT flagged — we only catch the
        # inline, unguarded deref that repeatedly breaks.
        if isinstance(inner, ast.Await):
            m = _is_ctx_call(inner.value, NULLABLE_CTX_METHODS)
            if m is not None:
                self.errors.append(
                    f"line {lineno}: {how} on the result of 'await ctx.{m}(...)' without a "
                    f"None-guard — ctx.{m}() may return None (a dead agent or a result that "
                    f"failed schema validation); assign it first and guard, e.g. "
                    f"'r = await ctx.{m}(...); if r: ...'"
                )

    def visit_Subscript(self, node: ast.Subscript) -> None:  # noqa: N802 (ast.NodeVisitor API)
        self._flag_unguarded(node.value, node.lineno, "subscript '[...]'")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802 (ast.NodeVisitor API)
        self._flag_unguarded(node.value, node.lineno, f"attribute '.{node.attr}'")
        self.generic_visit(node)


def _check_dsl_contract(tree: ast.Module, source: str, errors: list[str]) -> None:
    """Reject invalid ctx calls, nullable dereferences, and budget rebinding."""
    visitor = _DslContractVisitor()
    visitor.visit(tree)
    errors.extend(visitor.errors)
    for node in _budget_ctx_attributes(tree, source):
        if node.attr == "budget" and isinstance(node.ctx, (ast.Store, ast.Del)):
            errors.append(
                f"line {node.lineno}: ctx.budget is read-only; set budget_total when "
                "starting the workflow, or keep script-local limits in a local variable"
            )


def _extract_meta(tree: ast.Module, errors: list[str]) -> dict[str, Any] | None:
    for node in tree.body:
        # Accept both ``META = {...}`` (Assign) and ``META: dict = {...}``
        # (AnnAssign) — the annotated form parses to a different AST node but is
        # an equally valid module-level META definition.
        if isinstance(node, ast.Assign):
            if not any(isinstance(t, ast.Name) and t.id == META_NAME for t in node.targets):
                continue
            value_node: ast.expr | None = node.value
        elif isinstance(node, ast.AnnAssign):
            if not (isinstance(node.target, ast.Name) and node.target.id == META_NAME):
                continue
            value_node = node.value  # None for a bare ``META: dict`` declaration
        else:
            continue
        if value_node is None:
            errors.append(f"line {node.lineno}: {META_NAME} must be assigned a dict literal")
            return None
        try:
            value = ast.literal_eval(value_node)
        except (ValueError, SyntaxError, TypeError):
            errors.append(
                f"line {node.lineno}: {META_NAME} must be a pure literal "
                "(no calls, names, or comprehensions)"
            )
            return None
        if not isinstance(value, dict):
            errors.append(f"{META_NAME} must be a dict literal")
            return None
        return value
    errors.append(f"{META_NAME} dict is required at module level")
    return None


def _check_entrypoint(tree: ast.Module, errors: list[str]) -> None:
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == ENTRYPOINT:
            # The first parameter may be positional-only (``def workflow(ctx, /)``),
            # in which case it lives in ``posonlyargs`` rather than ``args``. The
            # runner calls ``workflow(ctx)`` positionally, so either form binds.
            args = node.args.posonlyargs + node.args.args
            if not args or args[0].arg != "ctx":
                errors.append(f"'{ENTRYPOINT}' must take 'ctx' as its first parameter")
                return
            # The runner calls ``workflow(ctx)`` and nothing else, so any further
            # parameter without a default raises TypeError the moment the run
            # starts, after the script was accepted.
            positional_defaults = len(node.args.defaults)
            required = [a.arg for a in args[1 : len(args) - positional_defaults]]
            required += [
                a.arg
                for a, default in zip(node.args.kwonlyargs, node.args.kw_defaults)
                if default is None
            ]
            if required:
                names = ", ".join(f"'{name}'" for name in required)
                errors.append(
                    f"'{ENTRYPOINT}' is called with 'ctx' only; give {names} a default "
                    "or remove it"
                )
            return
        if isinstance(node, ast.FunctionDef) and node.name == ENTRYPOINT:
            errors.append(f"'{ENTRYPOINT}' must be 'async def', not 'def'")
            return
    errors.append(f"missing entrypoint: 'async def {ENTRYPOINT}(ctx)'")


def validate(source: str, *, max_bytes: int = MAX_SCRIPT_BYTES) -> ValidationResult:
    """Statically validate a workflow script's source.

    Returns a ``ValidationResult``; never raises on bad scripts (errors are
    collected). Only raises if ``source`` is not a string.
    """
    try:
        size = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        # JSON allows a lone "\ud800", and a decoded request body can carry one.
        # It cannot be encoded, so it can never be stored or run: report it.
        return ValidationResult(
            ok=False, errors=["script contains an unpaired surrogate character"]
        )
    if size > max_bytes:
        return ValidationResult(ok=False, errors=[f"script exceeds max size of {max_bytes} bytes"])
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return ValidationResult(ok=False, errors=[f"syntax error: {exc}"])
    except (RecursionError, MemoryError):
        return ValidationResult(ok=False, errors=[_TOO_DEEP_ERROR])

    errors: list[str] = []
    compile_errors: list[str] = []
    try:
        visitor = _Validator()
        visitor.visit(tree)
        errors.extend(visitor.errors)

        meta = _extract_meta(tree, errors)
        _check_entrypoint(tree, errors)
        # Runtime-half of B3: reject names that would NameError in the sandbox
        # (e.g. an exception type or stdlib name the model used but the sandbox omits),
        # so authoring catches+regenerates before launch instead of failing mid-run.
        _check_undefined_names(source, errors)
        # Contract errors feed authoring retries before a malformed script can run.
        _check_dsl_contract(tree, source, errors)
        # ``ast.parse`` only parses. The compiler also refuses ``return``/``await``
        # outside a function and a ``nonlocal`` with no binding, and the runner
        # compiles the same way, so such a script could never run. Compiling does
        # not execute anything. Like the runner's ``compile``, this one inherits
        # the module's ``from __future__ import annotations``.
        try:
            compile(tree, "<workflow>", "exec")
        except SyntaxError as exc:
            compile_errors.append(f"syntax error: {exc}")
        # A module-level ``class`` statement compiles and then always fails at
        # ``exec`` (no ``__build_class__`` in the sandbox). It is kept with the
        # compile-stage errors: a run refuses the script, a save path keeps saving it.
        compile_errors.extend(_class_statement_errors(tree))
        errors.extend(compile_errors)
    except RecursionError:
        # Every walk above recurses with the tree's depth; a script deep enough
        # to exhaust the stack is refused, not surfaced as a server error.
        return ValidationResult(ok=False, errors=[_TOO_DEEP_ERROR])

    return ValidationResult(ok=not errors, errors=errors, meta=meta, compile_errors=compile_errors)


# Best-effort substrings of the SyntaxError messages CPython raises when the
# source ENDS inside an unfinished construct: an open bracket, an open
# triple-quoted string, or bare end of input. The list is not exhaustive and
# the wording is CPython's, so ``_ends_mid_construct`` also treats any syntax
# error reported on the source's last line as cut off; that fallback covers
# shapes with other messages, such as an unterminated one-line string or a
# statement left unfinished at end of input.
_CUT_OFF_SYNTAX_MARKERS = (
    "was never closed",
    "unterminated triple-quoted string",
    "unexpected EOF",
)


def _strip_fence(text: str) -> str:
    """Strip a leading/trailing ``` fence if the model wrapped the script."""
    t = text.strip()
    if t.startswith("```"):
        # Peel ONLY the opening-fence line and the trailing fence — never split
        # on every ```, or a literal triple-backtick inside the script body
        # (e.g. ``return "```"``) would truncate the script mid-statement.
        if t.endswith("```"):
            t = t[:-3]
        newline = t.find("\n")
        if newline != -1:
            t = t[newline + 1 :]  # drop ``` / ```python / ```py opening line
        else:
            t = t[3:]  # single-line fence: drop just the opening ```
            if t.startswith("python"):
                t = t[len("python") :]
            elif t.startswith("py"):
                t = t[len("py") :]
    return t.strip() + "\n"


def _ends_mid_construct(source: str, errors: list[str]) -> bool:
    """True when ``source`` failed to parse because it stops mid-construct.

    That is what a reply cut off at the output limit looks like: an open
    bracket or string at end of input, or a syntax error on the last line.
    Only consulted after ``validate`` reported a syntax error, so the re-parse
    runs on the failure path and never on a size-rejected script.
    """
    if not any(error.startswith("syntax error:") for error in errors):
        return False
    try:
        ast.parse(source)
    except SyntaxError as exc:
        if any(marker in (exc.msg or "") for marker in _CUT_OFF_SYNTAX_MARKERS):
            return True
        last_line = len(source.rstrip().splitlines())
        return exc.lineno is not None and exc.lineno >= last_line
    except (RecursionError, MemoryError, ValueError):
        return False
    return False
