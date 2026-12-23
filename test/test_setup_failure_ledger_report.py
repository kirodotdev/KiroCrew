"""A worker whose session fails to start gets a ``blocked`` report on its item.

The worker never ran, so without this its item stayed open with no reason until
the stale backstop (1000-worker run: 408 items). The gateway files the error text
as one ``blocked`` report, recorded as a worker's own, so the conductor wakes.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import conductor_wake, session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import setup_failure_report as sfr
from kiro_crew.dashboard import worker_recovery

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


def test_a_report_the_host_had_no_descriptor_for_is_filed_later(_recorded, monkeypatch) -> None:
    """The shortage that failed the start failed the report too, so its conductor waited."""
    item_id = _bound_item()
    reads = [OSError(24, "Too many open files")] * 2
    real = wl.read_binding

    def read_binding(key: str, *, strict: bool = False) -> Any:
        if reads:
            if strict:
                raise reads.pop()
            return None
        return real(key, strict=strict)

    monkeypatch.setattr(wl, "read_binding", read_binding)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0, 0.0))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == item_id
    assert wl.read_work_item(CONDUCTOR, item_id).status == "blocked"


def test_a_report_that_never_finds_room_ends_without_raising(_recorded, monkeypatch) -> None:
    _bound_item()

    def read_binding(key: str, *, strict: bool = False) -> Any:
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(wl, "read_binding", read_binding)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0, 0.0))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""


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


@pytest.mark.parametrize("rebound", [False, True])
def test_a_worker_released_while_the_report_waited_blocks_nothing(
    _recorded, monkeypatch: pytest.MonkeyPatch, rebound: bool
) -> None:
    """The binding is read before the board is waited for. A release in between leaves the
    item open for its next worker, so the former worker's error does not land on it."""
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    item_id = _bound_item()

    def released(*_a: Any, **_k: Any) -> tuple[str, None]:
        wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=WORKER)
        if rebound:
            wl.apply_conductor_action(
                CONDUCTOR, "bind", item_id=item_id, worker_session_key="chat-next-worker"
            )
        return "unit-w", None

    monkeypatch.setattr(wlh, "_acting_unit", released)
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert (after.status, after.worker_session_key) == (
        None,
        "chat-next-worker" if rebound else None,
    )
    assert _recorded == []


def test_a_recovery_trace_for_a_former_worker_is_refused() -> None:
    item_id = _bound_item()
    wake = worker_recovery._iso_in(60)
    with pytest.raises(wl.WorkLedgerError, match="not bound to that worker"):
        wl.apply_recovery_report(
            CONDUCTOR, item_id, summary="x", wake_at=wake, worker_key="chat-former"
        )
    assert wl.apply_recovery_report(
        CONDUCTOR, item_id, summary="x", wake_at=wake, worker_key=WORKER
    )


def test_every_gateway_report_names_the_worker_it_is_about() -> None:
    """Each ``record_gateway_report`` over a fabric ledger write passes ``worker_key``."""
    import ast
    from pathlib import Path

    names = {"apply_setup_failure_report", "apply_recovery_report"}
    seen = 0
    for path in Path(sfr.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in names):
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Attribute) or node.attr not in names:
                continue
            calls = [
                c
                for c in ast.walk(ast.parse(text))
                if isinstance(c, ast.Call)
                and any(
                    isinstance(a, ast.Attribute) and (a.lineno, a.attr) == (node.lineno, node.attr)
                    for a in (c.func, *c.args)
                )
            ]
            assert {"worker_key", "asks"} <= {k.arg for c in calls for k in c.keywords}, (
                path.name,
                node.lineno,
            )
            seen += 1
    assert seen == 5


def test_a_question_filed_while_the_report_waited_is_kept(_recorded, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    item_id = _bound_item()

    def asked(*_a: Any, **_k: Any) -> tuple[str, None]:
        wl.apply_guard_report(CONDUCTOR, item_id, summary="which one?")
        return "unit-w", None

    monkeypatch.setattr(wlh, "_acting_unit", asked)
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert (after.status, after.summary, _recorded) == ("question", "which one?", [])


def test_a_resumes_trace_keeps_a_question_until_it_is_answered() -> None:
    item_id = _bound_item()
    wl.apply_guard_report(CONDUCTOR, item_id, summary="which one?")

    def trace() -> Any:
        return wl.apply_recovery_report(
            CONDUCTOR,
            item_id,
            summary="x",
            wake_at=worker_recovery._iso_in(60),
            worker_key=WORKER,
            asks=worker_recovery.asks,
        )

    assert trace() is None
    assert wl.read_work_item(CONDUCTOR, item_id).summary == "which one?"
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="that one")
    assert trace() is not None


def test_a_report_tried_again_stays_with_the_item_of_the_failed_start(
    _recorded, monkeypatch
) -> None:
    """During the wait the conductor closes that item and gives the worker another one."""
    first, second = _bound_item(), _new_item()
    real, failed = wl.read_work_item, []

    def read(key: str, item_id: str, *, strict: bool = False) -> Any:
        if strict and not failed:
            failed.append(item_id)
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
            wl.apply_conductor_action(CONDUCTOR, "bind", item_id=second, worker_session_key=WORKER)
            raise OSError(24, "Too many open files")
        return real(key, item_id, strict=strict)

    monkeypatch.setattr(wl, "read_work_item", read)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    assert failed == [first] and wl.read_work_item(CONDUCTOR, second).status is None


def test_a_report_the_crew_log_did_not_take_is_filed_once_it_does(_recorded, monkeypatch) -> None:
    from kiro_crew.crew_log import emit as crew_log_emit

    item_id = _bound_item()
    lands, took = crew_log_emit.on_work_recorded, []

    def backed_up(unit: str, data: dict[str, Any], **kw: Any) -> bool:
        took.append(unit)
        return len(took) > 1 and lands(unit, data, **kw)

    monkeypatch.setattr(crew_log_emit, "on_work_recorded", backed_up)
    monkeypatch.setattr(session_ledger, "newest_work_unit", lambda _key: "unit-c")
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == item_id
    assert wl.read_work_item(CONDUCTOR, item_id).status == "blocked"
    assert len(_recorded) == 1


LATER_NS = 4_000_000_000_000_000_000  #: a file time past every failure's


class _Stamps:
    """The ledger's clock: each write is stamped with the second it is set to."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew import work_ledger_writes

        self.second = 10
        for module in (work_ledger_writes, wl, sfr):
            monkeypatch.setattr(module, "_now_iso", self.now)
        monkeypatch.setattr("kiro_crew.work_ledger_records._now_iso", self.now)

    def now(self) -> str:
        return f"2026-12-23T10:00:{self.second:02d}+00:00"


@pytest.mark.parametrize("rebound", [False, True])
def test_a_binding_read_late_is_the_failed_starts_only_when_it_is_older(
    _recorded, monkeypatch, rebound
) -> None:
    first, second = _bound_item(), _new_item()
    real, failed = wl.read_binding, []

    def read(key: str, *, strict: bool = False) -> Any:
        if not strict or failed:
            return real(key, strict=strict)
        failed.append(key)
        os.utime(wl.binding_path(WORKER), ns=(1, 1))  # bound long before the failure
        if rebound:
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
            wl.apply_conductor_action(CONDUCTOR, "bind", item_id=second, worker_session_key=WORKER)
            os.utime(wl.binding_path(WORKER), ns=(LATER_NS, LATER_NS))
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(wl, "read_binding", read)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    got = asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR))
    assert got == ("" if rebound else first)
    assert wl.read_work_item(CONDUCTOR, second).status is None


def test_a_report_newer_than_the_failure_is_kept(_recorded, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    stamps = _Stamps(monkeypatch)
    item_id = _bound_item()
    stamps.second = 20

    def resumed(*_a: Any, **_k: Any) -> tuple[str, None]:
        stamps.second = 30
        wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="at work")
        return "unit-w", None

    monkeypatch.setattr(wlh, "_acting_unit", resumed)
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    assert wl.read_work_item(CONDUCTOR, item_id).summary == "at work"


def test_a_resumes_trace_keeps_an_ask_the_person_has_not_answered() -> None:
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="half way")
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert worker_recovery.asks(CONDUCTOR, item) is False
    wl.apply_ask_record(CONDUCTOR, item_id, what="ship it?")
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "progress" and worker_recovery.asks(CONDUCTOR, item) is True
    assert worker_recovery.open_item(WORKER) is None
