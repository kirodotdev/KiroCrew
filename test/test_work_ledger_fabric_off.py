"""The work ledger's runtime-fabric seams: off, main's bounds and main's header."""

from __future__ import annotations

import json
import sys

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR

from kiro_crew import work_ledger as wl
from kiro_crew import work_vocab

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated_home = work_ledger_helpers._isolated_home


def _header() -> dict:
    return json.loads((wl.conductor_dir(CONDUCTOR) / "conductor.json").read_text("utf-8"))


def test_off_the_fold_bound_and_the_goal_header_are_mains():
    # B=41b3bb88f3c value: work_vocab.WORK_STORED_ITEM_LIMIT
    assert work_vocab.work_stored_item_limit() == work_vocab.WORK_STORED_ITEM_LIMIT == 256
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=8)
    assert "concurrency_cap_set" not in _header()
    with pytest.raises(wl.WorkLedgerError, match="between 1 and 32"):
        wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=33)
    assert "kiro_crew.work_ledger_writes_fabric" not in sys.modules


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_fold_bound_is_lifted_and_a_given_cap_is_marked():
    assert work_vocab.work_stored_item_limit() == 1_000_000
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=8)
    assert _header()["concurrency_cap_set"] is True
