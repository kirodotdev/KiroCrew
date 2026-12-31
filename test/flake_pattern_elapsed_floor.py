"""The K26 tickless-elapsed-floor detector of ``test_flake_pattern_ratchet.py``.

On Windows through Python 3.12 ``time.monotonic()`` and ``time.time()`` step once per
timer tick (1/64 s), so a span read off them can come out up to a tick short of the
sleep or window it measured, and further short when the code under test waited on a
different clock (``platform_compat.awake_now()``). ``assert elapsed >= 0.3`` then
fails as ``0.296 >= 0.3`` (testing-conventions "Wall-clock races"). K26 counts a lower
bound on a real-clock span against a positive literal or an ALL-CAPS constant with no
slack taken off: ``>=`` / ``>`` with the span on the left, ``<=`` / ``<`` with it on
the right, and unittest's ``assertGreater`` / ``assertGreaterEqual`` with the span
first or ``assertLess`` / ``assertLessEqual`` with it second. The span is what K8
calls a real-clock span, or the difference of two stored stamps (``seen["done"]``,
``self.t0``) that the test fills from real clock reads.

It does not count a limit with slack taken off (``0.3 - CLOCK_SLACK``,
``_BUDGET * 0.9``, any quotient), a span against another span, a bound of zero or
below, a span off a clock the test drives, or
:func:`clock_tick_helpers.assert_elapsed_at_least`, which applies the slack.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from flake_pattern_k8 import _CONSTANT, _STRONG, _Clocks, _dotted, _span

K26_TRIGGERS = ("assert",)

#: unittest asserts -> the argument the span sits in for it to be a lower bound.
_UNITTEST_LOWER = {
    "assertGreater": 0,
    "assertGreaterEqual": 0,
    "assertLess": 1,
    "assertLessEqual": 1,
}
_STAMP_NODES = (ast.Subscript, ast.Attribute)


def _literal(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return None if isinstance(node.value, bool) else float(node.value)
    return None


def _floor_limit(node: ast.AST) -> bool:
    """A positive literal, an ALL-CAPS constant, or a product or sum of them.

    A subtraction, a product with a fraction or any quotient may take slack off, so
    none of them is a bare floor."""
    value = _literal(node)
    if value is not None:
        return value > 0
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = node.id if isinstance(node, ast.Name) else node.attr
        return bool(_CONSTANT.match(name))
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add)):
        sides = (_literal(node.left), _literal(node.right))
        if isinstance(node.op, ast.Mult) and any(v is not None and v < 1 for v in sides):
            return False
        return _floor_limit(node.left) and _floor_limit(node.right)
    return False


def _outermost_function(module, node: ast.AST) -> ast.AST | None:
    fn = module.enclosing_function(node)
    while fn is not None:
        outer = module.enclosing_function(fn)
        if outer is None:
            return fn
        fn = outer
    return None


def _stored_real_stamps(clocks: _Clocks, module, fn: ast.AST) -> set[str]:
    """The slots *fn* (nested helpers too) stores a real clock read in, as source
    text: ``seen['t']`` for ``seen["t"] = time.monotonic()``, ``self.t0``, and
    ``at['t']`` for ``at.setdefault("t", time.monotonic())``."""
    slots: set[str] = set()
    for node in ast.walk(fn):
        if clocks.kind(node) != "real":
            continue
        parent = module.parents.get(node)
        if isinstance(parent, ast.Assign):
            slots.update(ast.unparse(t) for t in parent.targets if isinstance(t, _STAMP_NODES))
        elif (
            isinstance(parent, ast.Call)
            and isinstance(parent.func, ast.Attribute)
            and parent.func.attr == "setdefault"
            and len(parent.args) == 2
            and parent.args[1] is node
        ):
            slots.add(f"{ast.unparse(parent.func.value)}[{ast.unparse(parent.args[0])}]")
    return slots


def _stored_stamp_span(clocks: _Clocks, module, node: ast.AST) -> bool:
    """``seen["end"] - seen["start"]`` in a test that stores real clock reads that
    way, directly or through a name it assigns: K8's name tracing cannot see them."""
    if isinstance(node, ast.Name):
        fn = module.enclosing_function(node)
        values = clocks.values(fn, node.id)
        return any(
            _stored_stamp_span(clocks, module, v) for v in values if not isinstance(v, ast.Name)
        )
    if not (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Sub)
        and isinstance(node.left, _STAMP_NODES)
        and isinstance(node.right, _STAMP_NODES)
    ):
        return False
    fn = _outermost_function(module, node)
    if fn is None:
        return False
    slots = _stored_real_stamps(clocks, module, fn)
    return ast.unparse(node.left) in slots and ast.unparse(node.right) in slots


def _floor(clocks: _Clocks, module, span: ast.AST, limit: ast.AST) -> bool:
    if not _floor_limit(limit):
        return False
    fn = module.enclosing_function(span)
    return _span(clocks, fn, span) == _STRONG or _stored_stamp_span(clocks, module, span)


def k26_tickless_elapsed_floor(module) -> Iterable[ast.AST]:
    clocks = _Clocks(module)
    for node in module.asserts:
        if not isinstance(node.test, ast.Compare):
            continue
        left = node.test.left
        for op, right in zip(node.test.ops, node.test.comparators):
            if (isinstance(op, (ast.Gt, ast.GtE)) and _floor(clocks, module, left, right)) or (
                isinstance(op, (ast.Lt, ast.LtE)) and _floor(clocks, module, right, left)
            ):
                yield node
                break
            left = right
    for call in module.calls:
        position = _UNITTEST_LOWER.get(_dotted(call.func).rsplit(".", 1)[-1])
        if position is not None and len(call.args) >= 2:
            span, limit = call.args[position], call.args[1 - position]
            if _floor(clocks, module, span, limit):
                yield call


_TIME = "import time\n"
K26_CASES: tuple[tuple[str, ...], str] = (
    (
        _TIME + "def test_x():\n    t0 = time.monotonic()\n    time.sleep(0.3)\n"
        "    assert time.monotonic() - t0 >= 0.3\n",
        _TIME + "def test_x():\n    t0 = time.monotonic()\n    run()\n"
        "    elapsed = time.monotonic() - t0\n    assert elapsed > 0.2\n",
        "def test_x():\n    assert 0.3 <= elapsed\n",
        "def test_x():\n    assert 0.15 < elapsed < 1.0\n",
        _TIME + "def test_x():\n    assert time.perf_counter() - t0 >= WINDOW_SECS\n",
        _TIME + "def test_x():\n    assert time.time() - t0 >= 2 * _POLL\n",
        # Stamps stored in a container by a nested callback: the 0.296 >= 0.3 shape.
        _TIME + "def test_x():\n    seen = {}\n    def probe():\n"
        "        seen['done'] = time.monotonic()\n    at = {}\n"
        "    def cancel():\n        at.setdefault('t', time.monotonic())\n"
        "    assert at['t'] - seen['done'] >= 0.3\n",
        _TIME + "def test_x():\n    seen = {}\n    seen['a'] = time.monotonic()\n"
        "    seen['b'] = time.monotonic()\n    elapsed = seen['b'] - seen['a']\n"
        "    assert elapsed >= 0.3\n",
        _TIME + "class T:\n    def test_x(self):\n        self.t0 = time.monotonic()\n"
        "        self.t1 = time.monotonic()\n        assert self.t1 - self.t0 >= 0.1\n",
        "class T(TestCase):\n    def test_x(self):\n"
        "        self.assertGreaterEqual(elapsed, 0.5)\n",
        "class T(TestCase):\n    def test_x(self):\n        self.assertLess(0.5, took)\n",
    ),
    # Slack taken off, the shared helper, a span against a span, a zero floor, a
    # driven clock, an upper bound, stored stamps with no real clock, and flake-ok.
    _TIME + "def test_x(clock, min_duration):\n    t0 = time.monotonic()\n"
    "    assert time.monotonic() - t0 >= 0.3 - CLOCK_SLACK\n"
    "    assert_elapsed_at_least(time.monotonic() - t0, 0.3)\n"
    "    assert elapsed >= min_duration\n    assert elapsed >= 0\n"
    "    assert clock.monotonic() - t0 >= 0.3\n    assert elapsed < 5.0\n"
    "    assert elapsed >= _BUDGET * 0.9\n    assert elapsed >= _BUDGET / 2\n"
    "    assert count - before >= 1\n    assert elapsed >= 0.3  # flake-ok: frozen clock\n"
    "def test_y():\n    assert stats['end'] - stats['start'] >= 0.3\n"
    "    assert self.end_count - self.start_count >= 3\n"
    "def test_d(clock):\n    seen['a'] = clock.monotonic()\n    t = time.monotonic()\n"
    "    assert seen['b'] - seen['a'] >= 0.3\n    assert elapsed >= WINDOW / SCALE\n"
    "def test_e():\n    self.t0 = time.time()\n"
    "    assert stats['rows_after'] - stats['rows_before'] >= 1\n"
    "class T(TestCase):\n    def test_z(self):\n        self.assertGreater(count, 3)\n",
)
