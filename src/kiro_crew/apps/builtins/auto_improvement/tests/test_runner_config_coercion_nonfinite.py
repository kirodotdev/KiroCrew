import math

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import runner


@pytest.mark.parametrize("fn", [runner._pos_int, runner._opt_int])
@pytest.mark.parametrize("value", [float("inf"), -float("inf"), float("nan")])
def test_int_coercion_falls_back_on_non_finite(fn, value):
    assert fn(value, 7) == 7


@pytest.mark.parametrize("fn", [runner._pos_float, runner._opt_float])
@pytest.mark.parametrize("value", [float("inf"), "Infinity", "1e999", float("nan"), "nan"])
def test_float_coercion_never_yields_a_non_finite_cap(fn, value):
    out = fn(value, 2.5)
    assert out == 2.5 and math.isfinite(out)


@pytest.mark.parametrize(
    "fn", [runner._pos_int, runner._opt_int, runner._pos_float, runner._opt_float]
)
@pytest.mark.parametrize("value", [True, False])
def test_a_bool_is_not_a_number_setting(fn, value):
    assert fn(value, 7) == 7
