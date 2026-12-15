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
    assert record is not None and "concurrency_cap_set" not in record.to_dict()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and record.concurrency_cap_set is True
    assert record.to_dict()["concurrency_cap_set"] is True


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


def test_every_write_of_the_conductor_file_keeps_the_stored_mark():
    """The store writes the header as stored (``to_stored_dict``), never as a reader
    gets it (``to_dict``), so a write main adds later cannot drop a mark set on."""
    import ast
    import inspect

    from kiro_crew import work_ledger_writes

    writes: list[str] = []
    for module in (wl, work_ledger_writes):
        tree = ast.parse(inspect.getsource(module))
        names = {
            t.id
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign) and "_CONDUCTOR_FILE" in ast.unparse(n.value)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and ast.unparse(call.func) == "_write_record"):
                continue
            path = ast.unparse(call.args[0])
            if "_CONDUCTOR_FILE" in path or path in names:
                writes.append(f"{module.__name__}:{call.lineno}:{ast.unparse(call.args[1])}")
    assert len(writes) >= 6, writes
    assert all(w.endswith(".to_stored_dict()") for w in writes), writes


def _on_cap_then_off_write(monkeypatch, cap: int, off_cap: int | None = None) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g", concurrency_cap=cap)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    if off_cap is not None:
        wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=off_cap)
    wl.apply_conductor_action(CONDUCTOR, "goal", goal="g2")


def test_off_a_write_keeps_a_cap_an_on_run_set_above_mains_range_and_shows_mains(monkeypatch):
    """Off, a header write stores the person's on cap back, while every reader gets 32."""
    from kiro_crew.dashboard.warm_task_brief_inputs import ledger_digest

    _on_cap_then_off_write(monkeypatch, 100)
    assert _header()["concurrency_cap"] == 100
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and record.concurrency_cap == 32
    assert record.to_dict()["concurrency_cap"] == 32
    assert "concurrency_cap_set" not in record.to_dict()
    mains = wl.ConductorRecord.from_dict({**record.to_dict(), "concurrency_cap": 32})
    assert ledger_digest(record, [], {}) == ledger_digest(mains, [], {})


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_again_a_cap_set_on_survives_an_off_write_and_an_off_cap_wins(monkeypatch):
    _on_cap_then_off_write(monkeypatch, 100)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and (record.concurrency_cap, record.concurrency_cap_set) == (
        100,
        True,
    )
    _on_cap_then_off_write(monkeypatch, 100, off_cap=20)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    record = wl.read_conductor(CONDUCTOR)
    assert record is not None and record.concurrency_cap == 20


#: A goal header main b355acc73b7 wrote, and the same header after main's
#: ``goal`` write with ``concurrency_cap=20`` (both taken from main once).
_MAIN_HEADER = (
    b'{\n  "concurrency_cap": 8,\n  "created_at": "2026-12-01T00:00:00+00:00",\n'
    b'  "created_total": 0,\n  "depth": 0,\n  "generation": "7757152974eafdcb",\n'
    b'  "goal": "g",\n  "goal_id": "40a09e23603f1c80",\n  "goal_items_base": 0,\n'
    b'  "goal_version": 1,\n  "parent_item": null,\n  "recorded_at": "",\n'
    b'  "round": 0,\n  "round_started_at": "2026-12-01T00:00:00+00:00",\n'
    b'  "schema": 1,\n  "slot_key": "chat-1-conductor"\n}\n'
)
_MAIN_HEADER_CAP_20 = _MAIN_HEADER.replace(
    b'"concurrency_cap": 8', b'"concurrency_cap": 20'
).replace(b'"goal_version": 1', b'"goal_version": 2')


@pytest.mark.parametrize(
    "cap,expected",
    [
        (20, _MAIN_HEADER_CAP_20),
        (8, _MAIN_HEADER.replace(b'"goal_version": 1', b'"goal_version": 2')),
    ],
)
def test_off_a_goal_write_of_a_main_header_writes_mains_bytes(monkeypatch, cap, expected):
    """The whole header, not one key: off, the kept cap (R2) adds nothing to a header
    main wrote."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    path = wl.conductor_dir(CONDUCTOR) / "conductor.json"
    path.write_bytes(_MAIN_HEADER)
    wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=cap)
    assert path.read_bytes() == expected
