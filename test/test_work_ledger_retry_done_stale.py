"""A retry's new ``done`` hands the move back to the conductor, so it is not stale.

A ``verdict: fail`` on an open item hands the move to the worker (a retry). When the
worker then reports ``done`` again the move is the conductor's to accept, but the old
``fail`` still sat on the item, so ``is_stale`` kept calling the worker the owner and
flagged a finished worker as gone once the quiet window ran out. The local report,
the ingested peer report and the crew-log fold all apply the same rule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, _new_item

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import entry_types, projection, schema

_isolated_home = work_ledger_helpers._isolated_home


def _later() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=wl.DEFAULT_STALE_WINDOW_SECS * 4)


def _failed_once() -> str:
    item_id = _new_item(acceptance={"kind": "human_approval"})
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="first try")
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="fail", fails=1)
    return item_id


def test_a_retry_done_waiting_on_the_conductor_is_not_stale():
    item_id = _failed_once()
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="retry finished")

    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    assert item.verdict is None
    assert wl.is_stale(item, worker_running=False, now=_later()) is False
    assert wl.is_stale(item, worker_running=False, worker_closed=True) is False


def test_the_fail_verdict_still_hands_the_move_back_until_the_worker_reports_done():
    item_id = _failed_once()
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="retrying")

    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    assert item.verdict == "fail"
    assert wl.is_stale(item, worker_running=False, now=_later()) is True


def test_a_pass_verdict_is_kept_by_a_later_done():
    item_id = _new_item(acceptance={"kind": "human_approval"})
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="first try")
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="pass")
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="again")

    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.verdict == "pass"


@pytest.mark.parametrize(("status", "kept"), [("done", None), ("progress", "fail")])
def test_an_ingested_peer_report_applies_the_same_rule(status, kept):
    item_id = _failed_once()
    # A crew-bound item, planted the way the hub ingest tests plant one.
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    item.worker_instance_id = "inst-peer"
    wl._write_record(wl.item_path(CONDUCTOR, item_id), item.to_dict())

    wl.apply_remote_report(
        CONDUCTOR, item_id, status=status, summary="retry", reported_at="2026-10-31T00:00:00Z"
    )
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert after is not None and after.verdict == kept


def _entry(seq: int, actor: str, action: str, **fields: Any) -> schema.Entry:
    data: dict[str, Any] = {"slot": "member-board", "actor": actor, "by": "member-board"}
    data.update(action=action, item_id="it_0000abcd", **fields)
    return schema.Entry(
        type=entry_types.WORK_ENTRY_TYPE, seq=seq, time=1790000000000 + seq, src="test", data=data
    )


@pytest.mark.parametrize(("status", "kept"), [("done", None), ("progress", "fail")])
def test_the_fold_applies_the_same_rule(status, kept):
    state = projection._work_start()
    for entry in (
        _entry(1, "conductor", "create", title="t"),
        _entry(2, "worker", "report", status="done", summary="first try", board_copy=True),
        _entry(3, "conductor", "verdict", verdict="fail", fails=1),
        _entry(4, "worker", "report", status=status, summary="retry", board_copy=True),
    ):
        projection._work_step(state, entry)
    assert state["items"]["it_0000abcd"]["verdict"] == kept


def test_a_worker_log_report_joined_after_a_newer_fail_does_not_clear_it():
    # The operator's rebuild folds the board's units before the worker logs, so the
    # first try's worker-log ``done`` can land after the ``fail`` that ruled on it.
    state = projection._work_start()
    for entry in (
        _entry(1, "conductor", "create", title="t"),
        _entry(2, "conductor", "verdict", verdict="fail", fails=1),
        _entry(3, "worker", "report", status="done", summary="first try"),
    ):
        projection._work_step(state, entry)
    assert state["items"]["it_0000abcd"]["verdict"] == "fail"
