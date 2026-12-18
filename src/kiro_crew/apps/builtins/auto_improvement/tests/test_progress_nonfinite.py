import math

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import progress


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-Infinity", float("nan"), float("inf")])
def test_non_finite_cells_read_as_missing(value):
    assert progress._coerce_float(value) is None


def test_finite_cells_still_parse():
    assert progress._coerce_float(" 1.5 ") == 1.5
    assert math.isclose(progress._coerce_float(-2), -2.0)
