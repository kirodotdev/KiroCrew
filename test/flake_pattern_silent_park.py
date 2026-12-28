"""The K24 silent-park-expiry detector of ``test_flake_pattern_ratchet.py``.

A park that ignores its own expiry: ``<obj>.wait(timeout=N)`` with a literal
``N >= 2``, as a bare statement. ``threading.Event.wait`` answers False on expiry and
raises nothing, so the worker goes on un-parked when the budget runs out and the
assertions after it report an ordering violation that never happened: host load
dressed as a correctness bug. A consumed return (``assert ev.wait(5)``, an ``if not``
guard) is a held wait and does not match; a bound under 2 s is K9's. Process and
barrier waits raise on expiry instead, so a constructed receiver, one whose last name
says process, and a name bound from ``Popen``, ``Process``, ``Barrier`` or a
``spawn`` helper anywhere in the outermost enclosing function are left out. Known
misses: an Event bound to such a name, or to a name a sibling nested def binds to a
barrier; known over-counts: a barrier reached through an attribute (``self.barrier``)
or bound at module level. A deliberate silent park carries ``# flake-ok: <reason>``.
The detector takes the ratchet's parsed module (``calls``, ``parents``,
``enclosing_function``, ``inside_raises_timeout``); the ratchet owns counting and runs
the cases kept here.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

K24_TRIGGERS = ("wait",)

#: Constructors whose ``.wait(timeout)`` raises on expiry instead of returning False.
_RAISING_WAITS = ("Popen", "Process", "Barrier")


def _callee(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _seconds(call: ast.Call) -> float | None:
    """The literal ``timeout=`` keyword or first argument, in seconds."""
    value = next((k.value for k in call.keywords if k.arg == "timeout"), None)
    if value is None and call.args:
        value = call.args[0]
    if isinstance(value, ast.Constant) and type(value.value) in (int, float):
        return float(value.value)
    return None


def _bound_to_raising_wait(module, node: ast.AST, name: str) -> bool:
    """``name`` is assigned, in the outermost function holding ``node`` (or the module),
    from a process or barrier constructor or a ``spawn`` helper. The outermost one, so a
    barrier the test binds and a nested worker ``def`` waits on is seen."""
    scope = module.enclosing_function(node)
    while scope is not None and module.enclosing_function(scope) is not None:
        scope = module.enclosing_function(scope)
    for assign in ast.walk(scope or module.tree):
        if not isinstance(assign, ast.Assign) or not isinstance(assign.value, ast.Call):
            continue
        bound = [
            n
            for t in assign.targets
            for n in ([t] if isinstance(t, ast.Name) else getattr(t, "elts", []))
        ]
        if not any(isinstance(n, ast.Name) and n.id == name for n in bound):
            continue
        callee = _callee(assign.value)
        if callee.endswith(_RAISING_WAITS) or "spawn" in callee.lower():
            return True
    return False


def k24_silent_park_expiry(module) -> Iterable[ast.AST]:
    for node in module.calls:
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "wait":
            continue
        if not isinstance(module.parents.get(node), ast.Expr):
            continue
        seconds = _seconds(node)
        if seconds is None or seconds < 2 or module.inside_raises_timeout(node):
            continue
        receiver = func.value
        if isinstance(receiver, ast.Call):
            # ``Popen(cmd).wait(10)``, ``Barrier(n).wait(5)``: a constructed
            # object, not a shared Event a worker parks on.
            continue
        name = receiver.id if isinstance(receiver, ast.Name) else ""
        if isinstance(receiver, ast.Attribute):
            name = receiver.attr
        if "proc" in name or name in ("child", "popen", "p"):
            continue
        if isinstance(receiver, ast.Name) and _bound_to_raising_wait(module, node, name):
            continue
        yield node


K24_CASES: tuple[tuple[str, ...], str] = (
    (
        "def worker():\n    release.wait(timeout=10)\n",
        "def worker():\n    gate.wait(30.0)\n",
        "def worker(self):\n    self.release.wait(timeout=5)\n",
        # An Event the test binds, parked on in a nested worker.
        "def test_x():\n    release = threading.Event()\n"
        "    def worker():\n        release.wait(timeout=10)\n",
    ),
    # A consumed return (assert / if-not), a process wait that raises on
    # expiry, and a short bound, which is K9's.
    "import pytest\ndef worker():\n    assert release.wait(timeout=10)\n"
    "    if not gate.wait(5):\n        raise AssertionError('never released')\n"
    "    proc.wait(timeout=30)\n    release.wait(0.5)\n"
    # Constructed or spawned processes and barriers raise on expiry.
    "    subprocess.Popen(cmd).wait(timeout=10)\n    threading.Barrier(2).wait(timeout=5)\n"
    "def held_spawn(self):\n    root = self._spawn_isolated()\n    root.wait(timeout=10)\n"
    "    tree, gc_pid = self._spawn_tree()\n    tree.wait(timeout=10)\n"
    "    server = subprocess.Popen(cmd)\n    server.wait(timeout=10)\n"
    # A barrier the test binds, waited on in a nested worker.
    "def test_fanout():\n    barrier = threading.Barrier(2)\n"
    "    def worker():\n        barrier.wait(timeout=5.0)\n",
)
