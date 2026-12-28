"""A second worker report, pushed while a first wake is still owed, keeps both briefs.

A busy or paused conductor refuses the fire, so the first wake stays owed with its
text. A tick a worker's push brings forward polls anyway, and the kernel has already
marked the first report reported: the wake text must name both items, or the first
report is never named in any wake.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from test_work_ledger_wake_delivery import CONDUCTOR  # noqa: F401
from test_work_ledger_wake_delivery import _isolated_home  # noqa: F401
from test_work_ledger_wake_delivery import _ledger_loop, _service

from kiro_crew import irq, ledger_wake, work_ledger


def _bound_item(worker: str) -> str:
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title=worker, acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=worker
    )
    return item_id


def test_a_pushed_report_while_a_wake_is_owed_keeps_the_first_reports_brief(tmp_path):
    """Ledger writes run with no event loop running: an on-loop lock is single-shot."""
    work_ledger.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    first, second = _bound_item("worker-a"), _bound_item("worker-b")
    service = _service(tmp_path)
    loop = _ledger_loop()
    service._loops[loop.id] = loop
    try:
        work_ledger.apply_worker_report(CONDUCTOR, first, status="done", summary="a")
        assert asyncio.run(service._monitor_tick_is_quiet(loop)) is False
        service._on_fire = AsyncMock(return_value=False)
        asyncio.run(service._run_fire_cycle(loop))
        single = service.pending_wake_briefs(loop.id)
        assert first in single, "precondition: the wake is owed"
        footer = single.rpartition("\n\n")[2]
        assert footer and first not in footer, "precondition: the probe adds a footer"

        work_ledger.apply_worker_report(CONDUCTOR, second, status="done", summary="b")
        service._pushed_running.add(loop.id)
        assert asyncio.run(service._monitor_tick_is_quiet(loop)) is False

        owed = service.pending_wake_briefs(loop.id)
        assert first in owed and second in owed
        assert owed.count(footer) == 1, "the footer closes the wake once"
        assert owed.endswith(footer)
        delivered = ledger_wake.wake_turn_text(owed)
        assert first in delivered and second in delivered
    finally:
        service.stop()


def _wake(service, loop, body: str) -> str:
    with patch.object(irq, "poll", return_value=irq.Verdict(irq.Outcome.WAKE, body)):
        assert asyncio.run(service._monitor_tick_is_quiet(loop)) is False
    return service.pending_wake_briefs(loop.id)


def test_an_owed_wake_gains_only_news_it_does_not_already_carry(tmp_path):
    """One wake is owed as the kernel wrote it; the same body seen again adds nothing."""
    service = _service(tmp_path)
    loop = _ledger_loop()
    service._loops[loop.id] = loop
    a, b, footer = "[work-ledger wake] item=it_1", "[work-ledger wake] item=it_2", "Read it."
    try:
        assert _wake(service, loop, f"{a}\n\n{footer}") == f"{a}\n\n{footer}"
        assert _wake(service, loop, f"{a}\n\n{footer}") == f"{a}\n\n{footer}"
        assert _wake(service, loop, f"{b}\n\n{footer}") == f"{a}\n\n{b}\n\n{footer}"
        assert _wake(service, loop, "") == f"{a}\n\n{b}\n\n{footer}"
        assert _wake(service, loop, "other") == f"{a}\n\n{b}\n\n{footer}\n\nother"
    finally:
        service.stop()
