"""A worker whose session fails to start gets a ``blocked`` report on its item.

The worker never ran, so without this its item stayed open with no reason until
the stale backstop (1000-worker run: 408 items). The gateway files the error text
as one ``blocked`` report, recorded as a worker's own, so the conductor wakes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import conductor_wake
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import setup_failure_report as sfr

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home

ERROR = "KAS managed MCP initialization failed: kirocrew-core: failed (401)"


def _bound_item() -> str:
    item_id = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    return item_id


@pytest.fixture
def _recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    entries: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(wlh, "_acting_unit", lambda *_a, **_k: ("unit-w", None))
    monkeypatch.setattr(wlh, "_conductor_unit", lambda *_a, **_k: "unit-c")

    def fake_record(unit: str, data: dict[str, Any], **_k: Any) -> bool:
        entries.append((unit, data))
        return True

    monkeypatch.setattr(crew_log_emit, "on_work_recorded", fake_record)
    return entries


def test_a_failed_start_leaves_a_blocked_report_with_the_error(_recorded) -> None:
    item_id = _bound_item()
    before = wl.read_work_item(CONDUCTOR, item_id)
    got = asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR))
    assert got == item_id
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert (after.status, after.reason) == ("blocked", None)
    assert ERROR in after.summary
    assert conductor_wake._report_stamp(
        after.to_dict() | {"events": []}
    ) != conductor_wake._report_stamp(before.to_dict() | {"events": []})
    assert [e["status"] for _u, e in _recorded] == ["blocked"]


def test_an_unbound_session_writes_nothing(_recorded) -> None:
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), "dashboard:nobody", ERROR)) == ""
    assert _recorded == []


def test_a_done_report_is_left_alone() -> None:
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="theirs", pr=1)
    assert wl.apply_setup_failure_report(CONDUCTOR, item_id, summary="x") is None
    assert wl.read_work_item(CONDUCTOR, item_id).status == "done"


def test_a_long_error_is_cut_to_the_summary_cap() -> None:
    from kiro_crew.work_ledger_records import MAX_SUMMARY_CHARS

    text = sfr.summary_for("x" * 5000)
    assert len(text) == MAX_SUMMARY_CHARS and text.startswith(sfr._PREFIX)


def test_only_a_turn_with_no_session_reports(monkeypatch) -> None:
    seen: list[str] = []

    async def fake(state: Any, key: str, text: str) -> str:
        seen.append(key)
        return ""

    monkeypatch.setattr(sfr, "record_setup_failure", fake)

    async def main() -> None:
        await sfr.note_turn_failure(SimpleNamespace(client=object(), state=1, session_key="a"), "e")
        await sfr.note_turn_failure(SimpleNamespace(client=None, state=1, session_key="b"), "e")
        await asyncio.gather(*list(sfr._IN_FLIGHT))

    asyncio.run(main())
    assert seen == ["b"]
