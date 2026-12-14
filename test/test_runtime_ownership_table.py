"""``runtime_ownership.table()``: the lease table callers use."""

from __future__ import annotations

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP, table


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_table_is_the_one_lease_table(monkeypatch, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    assert table() is RUNTIME_OWNERSHIP
    assert runtime_ownership.table() is runtime_ownership.RUNTIME_OWNERSHIP
