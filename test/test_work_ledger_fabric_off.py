"""The work ledger's runtime-fabric seams: off, main's bounds and main's header."""

from __future__ import annotations

import json

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR

from kiro_crew import work_ledger as wl
from kiro_crew import work_vocab

GAVE_UP = "Automatic resume gave up after"

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated_home = work_ledger_helpers._isolated_home


def _header() -> dict:
    return json.loads((wl.conductor_dir(CONDUCTOR) / "conductor.json").read_text("utf-8"))


def test_off_the_fold_bound_and_the_goal_header_are_mains(monkeypatch):
    # B=41b3bb88f3c value: work_vocab.WORK_STORED_ITEM_LIMIT
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert work_vocab.work_stored_item_limit() == work_vocab.WORK_STORED_ITEM_LIMIT == 256
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=8)
    assert "concurrency_cap_set" not in _header()
    with pytest.raises(wl.WorkLedgerError, match="between 1 and 32"):
        wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=33)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_fold_bound_is_lifted_and_a_given_cap_is_marked():
    assert work_vocab.work_stored_item_limit() == 1_000_000
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=8)
    assert _header()["concurrency_cap_set"] is True


def test_a_cap_mark_an_on_run_stored_survives_an_off_write(monkeypatch):
    """A person who set a cap with the fabric on, switched off and on again, still has
    a set cap: the off write keeps the stored mark, and only a client is not shown it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=8)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g2")
    assert _header()["concurrency_cap_set"] is True
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and "concurrency_cap_set" not in record.client_dict()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and record.concurrency_cap_set is True
    assert record.client_dict()["concurrency_cap_set"] is True


def test_off_the_seams_no_off_path_reaches_answer_mains_values(monkeypatch):
    """Off, these are read only inside an on branch, so no surface shows them; each
    still answers main's value (B=41b3bb88f3c: MAX_ITEMS_PER_CONDUCTOR, no fields)."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import mcp_dashboard_session_runs, work_ledger_records

    assert work_ledger_records.max_items_per_conductor() == 32
    assert mcp_dashboard_session_runs._dispatch_create_fields({"mcp_servers": []}, "it_1") == {}


def test_off_the_probe_reads_a_death_report_after_the_same_wait_as_a_repeat(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from types import SimpleNamespace

    from kiro_crew.probes import work_ledger as probe

    before = SimpleNamespace(kind="report", status="blocked", text="waiting on CI")
    death = SimpleNamespace(kind="report", status="blocked", text=f"{GAVE_UP} 3 tries.")
    # B=41b3bb88f3c value: ledger_wake.repeats_status("report", "blocked", "blocked")
    assert probe._repeats_status(before, death) is True
