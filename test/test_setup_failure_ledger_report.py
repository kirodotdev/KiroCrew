"""A worker whose session fails to start gets a ``blocked`` report on its item.

The worker never ran, so without this its item stayed open with no reason until
the stale backstop (1000-worker run: 408 items). The gateway files the error text
as one ``blocked`` report, recorded as a worker's own, so the conductor wakes.
"""

from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path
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


def _failing_once(real: Any, code: int, *, strict_only: bool = False) -> Any:
    """*real*, whose first call raises an I/O error."""
    failed: list[bool] = []

    def call(*args: Any, **kwargs: Any) -> Any:
        if not failed and (kwargs.get("strict") or not strict_only):
            failed.append(True)
            raise OSError(code, os.strerror(code))
        return real(*args, **kwargs)

    return call


@pytest.mark.parametrize("fails", ["the item under its lock", "the dirty marker"])
def test_a_report_the_host_had_no_room_for_is_filed_later(_recorded, monkeypatch, fails) -> None:
    """The shortage that failed the start failed the report too, so its conductor waited."""
    item_id = _bound_item()
    if fails == "the dirty marker":
        real_text = Path.read_text
        full = _failing_once(real_text, errno.EMFILE)

        def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
            read = full if self.name == wl.DIRTY_FILE else real_text
            return read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
    else:
        real = wl.read_work_item

        def read_item(*args: Any, strict: bool = False) -> Any:
            if strict:
                # The first strict read finds the item; the next is the one under its lock.
                strict_reads.append(1)
                return (real if len(strict_reads) == 1 else failing)(*args, strict=True)
            return real(*args) if failed_once() else None  # as an unreadable file reads

        failing = _failing_once(real, errno.EIO, strict_only=True)
        looks: list[int] = []
        strict_reads: list[int] = []

        def failed_once() -> bool:
            looks.append(1)
            return len(looks) > 1

        monkeypatch.setattr(wl, "read_work_item", read_item)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == item_id
    assert wl.read_work_item(CONDUCTOR, item_id).status == "blocked"


def test_a_binding_that_cannot_be_read_at_the_failure_is_not_read_later(
    _recorded, monkeypatch
) -> None:
    """A later read may find the worker's next item, so nothing is filed: the bell tells."""
    item_id = _bound_item()
    monkeypatch.setattr(wl, "read_binding", _failing_once(wl.read_binding, errno.EIO))
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    assert wl.read_work_item(CONDUCTOR, item_id).status is None and _recorded == []


def test_a_worker_given_another_item_before_the_report_runs_blocks_neither(
    _recorded, monkeypatch
) -> None:
    first, second = _bound_item(), _new_item()

    async def read_bound(turn: Any) -> None:
        if (owes := getattr(turn, "start_owes", None)) is not None:
            await asyncio.wait({owes})
        wl.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
        wl.apply_conductor_action(CONDUCTOR, "bind", item_id=second, worker_session_key=WORKER)

    monkeypatch.setattr(worker_recovery, "read_bound", read_bound)

    async def main() -> None:
        turn = SimpleNamespace(client=None, state=SimpleNamespace(), session_key=WORKER)
        await sfr.note_turn_failure(turn, ERROR)
        await asyncio.gather(*list(sfr._IN_FLIGHT))

    asyncio.run(main())
    assert wl.read_work_item(CONDUCTOR, second).status is None and _recorded == []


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

    async def fake(state: Any, key: str, text: str, owes: Any) -> str:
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


@pytest.mark.parametrize(
    ("status", "write"),
    [
        ("blocked", wl.apply_setup_failure_report),
        (
            "progress",
            lambda *a, **k: wl.apply_recovery_report(*a, wake_at=worker_recovery._iso_in(60), **k),
        ),
    ],
    ids=["failed start", "recovery trace"],
)
def test_a_gateway_report_is_the_items_last_report(status: str, write: Any) -> None:
    """The next bind clears ``status``; the last report's own stays, as for every report."""
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which one?")
    written = write(CONDUCTOR, item_id, summary="x")
    assert written["item"].last_report_status == status
    stored = wl.read_work_item(CONDUCTOR, item_id)
    assert (stored.status, stored.last_report_status) == (status, status)


def test_every_gateway_report_names_the_worker_it_is_about() -> None:
    """Each ``record_gateway_report`` over a fabric ledger write passes ``worker_key``."""
    import ast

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
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    first, second = _bound_item(), _new_item()
    tried: list[str] = []

    def unit(*_a: Any, **_k: Any) -> tuple[str, None]:
        tried.append("try")
        if len(tried) == 1:
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
            wl.apply_conductor_action(CONDUCTOR, "bind", item_id=second, worker_session_key=WORKER)
            raise OSError(errno.EMFILE, "Too many open files")
        return "unit-w", None

    monkeypatch.setattr(wlh, "_acting_unit", unit)
    monkeypatch.setattr(sfr, "_RETRY_WAITS", (0.0,))
    assert asyncio.run(sfr.record_setup_failure(SimpleNamespace(), WORKER, ERROR)) == ""
    assert len(tried) == 2 and wl.read_work_item(CONDUCTOR, second).status is None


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


def test_a_report_newer_than_the_failure_is_kept(_recorded, monkeypatch) -> None:
    """Also one of the same second: the stamps are whole seconds."""
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    monkeypatch.setattr(wl, "_now_iso", lambda: "2026-12-23T10:00:10+00:00")
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="before")

    def resumed(*_a: Any, **_k: Any) -> tuple[str, None]:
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
