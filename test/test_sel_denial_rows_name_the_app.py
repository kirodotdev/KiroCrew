"""Ratchet: an identity refusal an installed app's token reaches names the app.

A request made with an installed app's token carries the app's name as its app claim
(``request["app"]``) and the person the token acts for as ``request["user"]``. A gate
that refuses such a request for who the caller is (not the owner, not on this machine,
not an internal caller, a foreign origin) writes an ``api_access`` row whose
``caller_identity`` is that person. ``log_api_access(app=...)`` records the claim as
``metadata.app``; a refusal row that passes none cannot tell an operator reading the
audit log which installed app was refused. The refusal itself still happens, so only
the attribution is missing.

The scan reads :data:`GATE_MODULES`, the modules that hold such a gate, and counts
two shapes in them:

(a) A ``log_api_access(...)`` call that passes no ``app=`` (and no ``**`` mapping,
    which could carry one), whose ``caller=`` is not a string constant, and that
    writes a refusal. A refusal is an outcome literal ``"denied"`` or one ending in
    ``_denied`` (``"app_token_denied"``), also as a branch of a conditional. The
    outcome may be the literal itself, or a parameter of the function around the call
    that a call in the same module fills with one: directly, offloaded through
    ``asyncio.to_thread`` or ``run_in_executor``, or through a chain of such
    parameters. A constant caller (``"system"``, ``"unknown"``) is written where the
    request names no user, and an app token always names one. A refusal written after
    its function called one of :data:`APP_NAMING_GATES` is not counted: those gates
    refuse every app token themselves, in a row that names the app, so no app claim
    reaches the code after them.
(b) A call of the AWS consent writer ``audit_decision`` with a refusal ``outcome=``
    and no ``app=``. That writer takes no request and records the gateway as its
    caller, so the row of an app token its caller refuses names neither the person
    nor the app.

A row is ``<path under src/kiro_crew>::<function>``: for (a) the module-level function
or method that holds the ``log_api_access`` call, once however many refusals feed it,
and for (b) the one that holds the call. The rows that predate this ratchet are
listed in :data:`BASELINE_FILE`, and the list only shrinks: a new row fails
:func:`test_no_new_refusal_row_omits_the_app`, and a listed row the scan does not
report fails :func:`test_every_baseline_row_still_matches`.

shortcut: a gate in a module outside :data:`GATE_MODULES` is not read, and an outcome
held in a local variable, a callee reached through another module, and a gate call
nested below its function's top-level statements are not followed; widen the scan
when a refusal of one of those shapes lands.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
BASELINE_FILE = Path(__file__).resolve().parent / "sel_denial_rows_without_app_baseline.txt"

#: The modules that hold a gate an installed app's token can reach and that refuses it
#: for who the caller is, including the two gates that already name the app. A module
#: that gains such a gate is added here.
GATE_MODULES = (
    "dashboard/chat_fork_worktree.py",
    "dashboard/chat_handlers.py",
    "dashboard/crew_api_grant_requests.py",
    "dashboard/crew_api_grant_self.py",
    "dashboard/handlers/_shared_access.py",
    "dashboard/handlers/auth_mobile.py",
    "dashboard/handlers/autonudge.py",
    "dashboard/handlers/aws_consent.py",
    "dashboard/handlers/browser_ops.py",
    "dashboard/handlers/computer_use.py",
    "dashboard/handlers/decisions.py",
    "dashboard/handlers/external_terminal.py",
    "dashboard/handlers/kas_bundle.py",
    "dashboard/handlers/kas_login.py",
    "dashboard/handlers/knowledge_agent_context.py",
    "dashboard/handlers/mobile_connect.py",
    "dashboard/handlers/project_hooks_consent.py",
    "dashboard/handlers/redacted_reveal.py",
    "dashboard/handlers/secrets.py",
    "dashboard/handlers/session_ledger.py",
    "dashboard/handlers/source_providers.py",
    "dashboard/handlers/terminal.py",
    "dashboard/messaging_api/feishu_settings.py",
    "shared_crew/routes_invites.py",
)

#: The owner gates whose refusal row names the app, by module: the shared owner gate
#: and the secrets vault's own copy of it.
APP_NAMING_GATES = {
    "dashboard/handlers/_shared_access.py": "require_owner_dashboard_request",
    "dashboard/handlers/secrets.py": "_owner_only",
}

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_Func = ast.FunctionDef | ast.AsyncFunctionDef
#: Offloading calls, by the index of the function they run among their arguments.
_OFFLOADS = {"to_thread": 0, "run_in_executor": 1}
#: Writers that take no request: a refusal they record for a request names no app.
_REQUESTLESS_WRITERS = frozenset({"audit_decision"})


def _is_refusal(expr: ast.expr | None) -> bool:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value == "denied" or expr.value.endswith("_denied")
    if isinstance(expr, ast.IfExp):
        return _is_refusal(expr.body) or _is_refusal(expr.orelse)
    if isinstance(expr, ast.BoolOp):
        return any(_is_refusal(value) for value in expr.values)
    return False


def _is_constant(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.IfExp):
        return _is_constant(expr.body) and _is_constant(expr.orelse)
    if isinstance(expr, ast.BoolOp):
        return all(_is_constant(value) for value in expr.values)
    return False


def _name(func: ast.expr) -> str:
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _params(fn: _Func) -> set[str]:
    args = fn.args
    return {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}


class _Module:
    """One parsed module: each node's enclosing definitions and each scope's defs."""

    def __init__(self, rel: str, source: str) -> None:
        self.rel = rel
        self.tree = ast.parse(source)
        self.chain: dict[ast.AST, tuple[ast.AST, ...]] = {}
        #: ``(scope, name) -> def``: scope is the enclosing function, a class, or None.
        self.defs: dict[tuple[ast.AST | None, str], _Func] = {}
        self._index(self.tree, ())

    def _index(self, node: ast.AST, chain: tuple[ast.AST, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            self.chain[child] = chain
            if isinstance(child, (*_FUNCS, ast.ClassDef)):
                if isinstance(child, _FUNCS):
                    self.defs.setdefault((chain[-1] if chain else None, child.name), child)
                self._index(child, (*chain, child))
            else:
                self._index(child, chain)

    def calls(self) -> Iterator[ast.Call]:
        return (node for node in ast.walk(self.tree) if isinstance(node, ast.Call))

    def functions(self, node: ast.AST) -> list[_Func]:
        return [n for n in self.chain[node] if isinstance(n, _FUNCS)]

    def row(self, node: ast.AST) -> str:
        """The module-level function or method around *node*, as a baseline row."""
        names: list[str] = []
        for scope in self.chain[node]:
            names.append(getattr(scope, "name", ""))
            if isinstance(scope, _FUNCS):
                break
        return f"{self.rel}::{'.'.join(names) or '<module>'}"

    def resolve(self, at: ast.AST, func: ast.expr) -> _Func | None:
        """The def a call at *at* of *func* reaches in this module, if it is one."""
        if isinstance(func, ast.Name):
            for scope in reversed(self.functions(at)):
                if (scope, func.id) in self.defs:
                    return self.defs[(scope, func.id)]
            return self.defs.get((None, func.id))
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id in ("self", "cls"):
                classes = [n for n in self.chain[at] if isinstance(n, ast.ClassDef)]
                if classes:
                    return self.defs.get((classes[-1], func.attr))
        return None

    def after_naming_gate(self, node: ast.AST) -> bool:
        """Whether *node* follows a call of an app-naming owner gate in its function."""
        functions = self.functions(node)
        if not functions:
            return False
        body = functions[-1].body
        for index, statement in enumerate(body):
            if any(child is node for child in ast.walk(statement)):
                return any(
                    isinstance(n, ast.Call) and _name(n.func) in APP_NAMING_GATES.values()
                    for earlier in body[:index]
                    for n in ast.walk(earlier)
                )
        return False

    def invocations(self, call: ast.Call) -> Iterator[tuple[ast.expr, list[ast.expr]]]:
        """``(callee, positional args)`` of *call*, and of the call it offloads."""
        yield call.func, list(call.args)
        index = _OFFLOADS.get(_name(call.func))
        if index is not None and len(call.args) > index:
            yield call.args[index], list(call.args[index + 1 :])

    def fills_with_refusal(self, fn: _Func, param: str) -> bool:
        """Whether a call in this module passes a refusal into *fn*'s *param*."""
        pending, seen = [(fn, param)], set()
        while pending:
            target, name = pending.pop()
            if (id(target), name) in seen:
                continue
            seen.add((id(target), name))
            for call in self.calls():
                for callee, args in self.invocations(call):
                    if self.resolve(call, callee) is not target:
                        continue
                    arg = _bound(target, callee, args, call.keywords, name)
                    if _is_refusal(arg) and not self.after_naming_gate(call):
                        return True
                    if isinstance(arg, ast.Name):
                        outer = next(
                            (f for f in reversed(self.functions(call)) if arg.id in _params(f)),
                            None,
                        )
                        if outer is not None:
                            pending.append((outer, arg.id))
        return False

    def writes_refusal(self, call: ast.Call, outcome: ast.expr | None) -> bool:
        if _is_refusal(outcome):
            return not self.after_naming_gate(call)
        if not isinstance(outcome, ast.Name):
            return False
        for fn in reversed(self.functions(call)):
            if outcome.id in _params(fn):
                return self.fills_with_refusal(fn, outcome.id)
        return False

    def rows(self) -> set[str]:
        found: set[str] = set()
        for call in self.calls():
            for callee, _ in self.invocations(call):
                keywords = {kw.arg: kw.value for kw in call.keywords}
                if "app" in keywords or None in keywords:
                    continue
                name = _name(callee)
                if name == "log_api_access" and callee is call.func:
                    caller = keywords.get("caller")
                    if caller is not None and not _is_constant(caller):
                        if self.writes_refusal(call, keywords.get("outcome")):
                            found.add(self.row(call))
                elif name in _REQUESTLESS_WRITERS and _is_refusal(keywords.get("outcome")):
                    if not self.after_naming_gate(call):
                        found.add(self.row(call))
        return found


def _bound(
    fn: _Func, callee: ast.expr, args: list[ast.expr], keywords: list[ast.keyword], param: str
) -> ast.expr | None:
    """The argument a call with *args* and *keywords* binds to *fn*'s *param*."""
    for kw in keywords:
        if kw.arg == param:
            return kw.value
    positional = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    if isinstance(callee, ast.Attribute):
        positional = positional[1:]
    if param not in positional:
        return None
    index = positional.index(param)
    if index >= len(args) or any(isinstance(a, ast.Starred) for a in args[: index + 1]):
        return None
    return args[index]


def scan_source(rel: str, source: str) -> set[str]:
    """The rows one module's *source* holds, as ``<rel>::<function>``."""
    return _Module(rel, source).rows()


@functools.lru_cache(maxsize=1)
def scan() -> frozenset[str]:
    found: set[str] = set()
    for rel in GATE_MODULES:
        path = SRC_ROOT / rel
        if path.is_file():
            found |= scan_source(rel, path.read_text(encoding="utf-8"))
    return frozenset(found)


def read_baseline() -> set[str]:
    return {
        line.strip()
        for line in BASELINE_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }


def test_every_gate_module_is_still_there() -> None:
    missing = [rel for rel in GATE_MODULES if not (SRC_ROOT / rel).is_file()]
    assert not missing, (
        "GATE_MODULES names modules that are gone; point each entry at the module its "
        "gate moved to, and move its baseline rows with it:\n"
        + "".join(f"  src/kiro_crew/{rel}\n" for rel in missing)
    )


def test_no_new_refusal_row_omits_the_app() -> None:
    new = sorted(scan() - read_baseline())
    assert not new, (
        "These functions write a refusal row an installed app's token can reach and pass "
        "no app= to log_api_access, so the row names the person the token acts for but "
        "not the app:\n"
        + "".join(f"  src/kiro_crew/{row}\n" for row in new)
        + "Pass the request's app claim, as require_owner_dashboard_request in "
        "dashboard/handlers/_shared_access.py does: claim = request.get('app'), then "
        "app=claim if isinstance(claim, str) else ''. A helper that writes the row takes "
        "an app keyword its callers fill. Never add a row to "
        f"test/{BASELINE_FILE.name}; it only shrinks."
    )


def test_every_baseline_row_still_matches() -> None:
    stale = sorted(read_baseline() - scan())
    assert not stale, (
        f"These rows of test/{BASELINE_FILE.name} no longer match: the writer now passes "
        "app=, or it was renamed, moved or removed. Delete each row so the list only "
        "shrinks; a writer that was only renamed or moved keeps its row under the new "
        "name:\n" + "".join(f"  {row}\n" for row in stale)
    )


def test_the_owner_gates_that_name_the_app_keep_naming_it() -> None:
    for rel, gate in APP_NAMING_GATES.items():
        assert f"{rel}::{gate}" not in scan()
        tree = ast.parse((SRC_ROOT / rel).read_text(encoding="utf-8"))
        fn = next((n for n in tree.body if isinstance(n, _FUNCS) and n.name == gate), None)
        assert (
            fn is not None
        ), f"src/kiro_crew/{rel} no longer defines {gate}; update APP_NAMING_GATES"
        named = [
            call
            for call in ast.walk(fn)
            if isinstance(call, ast.Call)
            and _name(call.func) == "log_api_access"
            and any(kw.arg == "app" for kw in call.keywords)
            and any(kw.arg == "outcome" and _is_refusal(kw.value) for kw in call.keywords)
        ]
        assert named, (
            f"{gate} in src/kiro_crew/{rel} no longer writes its refusal row with app=; "
            "pass the request's app claim so a refused app token is named"
        )


_SHAPES = """
import asyncio

def direct(request):
    sel().log_api_access(caller=request.get("user"), operation="x", outcome="denied")

def named(request):
    claim = request.get("app")
    sel().log_api_access(
        caller=request["user"], operation="x", outcome="denied",
        app=claim if isinstance(claim, str) else "",
    )

def splat(request, **extra):
    sel().log_api_access(caller=request["user"], operation="x", outcome="denied", **extra)

def constant_caller(request):
    sel().log_api_access(caller="system", operation="x", outcome="denied")

def allowed(request):
    sel().log_api_access(caller=request["user"], operation="x", outcome="allowed")

def branch(request, ok):
    sel().log_api_access(caller=request["user"], operation="x", outcome="ok" if ok else "denied")

def helper(user, outcome):
    sel().log_api_access(caller=user, operation="x", outcome=outcome)

def feeds_helper(request):
    helper(request["user"], "app_token_denied")

def offloaded(*, caller, outcome):
    sel().log_api_access(caller=caller, operation="x", outcome=outcome)

async def feeds_offloaded(request):
    await asyncio.to_thread(offloaded, caller=request["user"], outcome="denied")

def chained(request, outcome):
    sel().log_api_access(caller=request["user"], operation="x", outcome=outcome)

def relay(request, result):
    chained(request, result)

def refuse(request):
    relay(request, "denied")

def only_allowed(request, outcome):
    sel().log_api_access(caller=request["user"], operation="x", outcome=outcome)

def feeds_only_allowed(request):
    only_allowed(request, "ok")

def closure(request):
    caller = request.get("user")

    def _audit(outcome):
        sel().log_api_access(caller=caller, operation="x", outcome=outcome)

    _audit("denied")

async def after_gate(request):
    denied = await require_owner_dashboard_request(request, "x")
    if denied is not None:
        return denied
    sel().log_api_access(caller=request["user"], operation="x", outcome="denied")

async def consent(request):
    await asyncio.to_thread(aws_consent.audit_decision, "*", outcome="denied", detail="x")

async def consent_named(request):
    await asyncio.to_thread(aws_consent.audit_decision, "*", outcome="denied", app="a")
"""


def test_the_scan_counts_each_shape_and_skips_the_rest() -> None:
    assert sorted(scan_source("m.py", _SHAPES)) == [
        "m.py::branch",
        "m.py::chained",
        "m.py::closure",
        "m.py::consent",
        "m.py::direct",
        "m.py::helper",
        "m.py::offloaded",
    ]


if __name__ == "__main__":
    print("\n".join(sorted(scan())))
