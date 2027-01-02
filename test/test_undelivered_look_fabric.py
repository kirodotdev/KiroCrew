"""With the Runtime Fabric on, a patrol and a needs-you list ask only about the records there are.

The patrol (``WorkLedgerProbe.observe``) and the needs-you list (``ledger_attention.rows``)
list the undelivered-call records once per look. What they say is what main says on the same
board, whatever its workers' records hold, and a record is told by the next look after it.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
from datetime import datetime, timezone
from unittest import mock

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, _new_item

from kiro_crew import ledger_attention, work_ledger
from kiro_crew.probes.work_ledger import WorkLedgerProbe

_isolated_home = work_ledger_helpers._isolated_home

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
WORKERS = ("chat-w0", "chat-w1", "chat-w2")


class _Budget:
    """A wake budget of one probe's own, in memory: every new token wakes once."""

    def __init__(self) -> None:
        self.seen: set[tuple[str, str]] = set()

    def already_woke(self, _conductor, item_id, token, *, watcher="") -> bool:
        return (item_id, token) in self.seen

    def within_rate_limit(self, _conductor, _item_id, *, now=None) -> bool:
        return True

    def note_wake(self, _conductor, item_id, *, token="", **_more) -> bool:
        self.seen.add((item_id, token))
        return True

    def delivered_seq(self, _conductor, _item_id, *, watcher="") -> int:
        return 0

    def forget_items(self, _conductor, _item_ids) -> bool:
        return True


class _Ctx:
    message = json.dumps({"conductor": CONDUCTOR})
    job = None


def _look(probe: WorkLedgerProbe) -> list[tuple]:
    """What one patrol says: each wake's key, weight and text."""
    probe.identity(_Ctx())
    return [(o.key, o.severity, o.brief) for o in probe.observe(_Ctx()).observations]


def _needs_you() -> list:
    return ledger_attention.rows(
        CONDUCTOR, running=lambda _key: False, closed=lambda _key: False, now=NOW
    )


def _as_main(look):
    """*look*, taken with the switch off."""
    with mock.patch.dict(os.environ, {"KIROCREW_RUNTIME_FABRIC": "0"}):
        return look()


def _bound(worker: str) -> str:
    item_id = _new_item(title=f"the work of {worker}")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=worker
    )
    return item_id


@pytest.fixture
def asked(monkeypatch) -> list[str]:
    """The workers whose record file a look went to."""
    found: list[str] = []
    real = work_ledger.undelivered_path

    def path(worker: str):
        found.append(worker)
        return real(worker)

    monkeypatch.setattr(work_ledger, "undelivered_path", path)
    return found


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_look_goes_only_to_the_records_there_are_and_tells_each_one(asked) -> None:
    items = {worker: _bound(worker) for worker in WORKERS}
    probe = WorkLedgerProbe(budget=_Budget())
    assert _look(probe) == [] and _needs_you() == []
    assert asked == [], "no worker has a record, and a look asked for one"

    work_ledger.note_undelivered("chat-w1", "work_report")
    asked.clear()
    ((key, _weight, brief),) = _look(probe)
    assert items["chat-w1"] in key and "work_report" in brief
    assert set(asked) == {"chat-w1"}

    work_ledger.note_undelivered("chat-w2", work_ledger.NOT_STARTED)
    asked.clear()
    ((_key, _weight, brief),) = _look(probe)
    assert items["chat-w2"] in brief and "worker=not_started" in brief
    assert [row.item_id for row in _needs_you()] == [items["chat-w2"]]
    assert set(asked) == {"chat-w1", "chat-w2"}


def _one_step(rng: random.Random) -> None:
    """One thing that happens to a board or to a worker's record. A step the board refuses,
    such as a second open item for one worker, changes nothing."""
    worker, step = rng.choice(WORKERS), rng.randrange(12)
    record = work_ledger.undelivered_path(worker)
    items = [i.item_id for i in work_ledger.list_work_items(CONDUCTOR) if not i.is_terminal]
    if step < 2 or not items:
        _new_item()
    elif step < 4:
        work_ledger.apply_conductor_action(
            CONDUCTOR, "bind", item_id=rng.choice(items), worker_session_key=worker
        )
    elif step < 8:
        what = rng.choice((work_ledger.NOT_STARTED, "work_report", "work_brief"))
        work_ledger.note_undelivered(rng.choice((worker, f"dashboard:{worker}")), what)
    elif step == 8:
        work_ledger.clear_undelivered(worker)
    elif step == 9:
        work_ledger.apply_worker_report(
            CONDUCTOR, rng.choice(items), status=rng.choice(("progress", "done")), summary="s"
        )
    elif step == 10 and record.exists():
        # A torn record, or another worker's under this one's name.
        others = [p for p in record.parent.iterdir() if p != record]
        record.write_bytes(others[0].read_bytes() if others and rng.random() < 0.5 else b"{")
    elif step == 11:
        work_ledger.apply_conductor_action(
            CONDUCTOR, "close", item_id=rng.choice(items), state="abandoned"
        )


@pytest.mark.usefixtures("runtime_fabric_on")
def test_every_look_says_what_it_says_on_main(tmp_path, monkeypatch) -> None:
    told: list[str] = []
    for seed in range(6):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / f"home-{seed}"))
        rng = random.Random(seed)
        ours, mains = WorkLedgerProbe(budget=_Budget()), WorkLedgerProbe(budget=_Budget())
        _new_item()
        for _ in range(40):
            with contextlib.suppress(work_ledger.WorkLedgerError):
                _one_step(rng)
            said = _look(ours)
            assert said == _as_main(lambda: _look(mains)), seed
            waiting = _needs_you()
            assert waiting == _as_main(_needs_you), seed
            told += [brief for _key, _weight, brief in said]
    for news in ("worker=not_started", "work_report", "work_brief", "status=done"):
        assert any(news in brief for brief in told), news


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_folder_that_cannot_be_listed_hides_no_record(monkeypatch) -> None:
    not_started = _bound("chat-w0")
    work_ledger.note_undelivered("chat-w0", work_ledger.NOT_STARTED)
    folder, listdir = work_ledger.undelivered_dir(), os.listdir

    def refused(path="."):
        if os.fspath(path) == os.fspath(folder):
            raise PermissionError(path)
        return listdir(path)

    monkeypatch.setattr(os, "listdir", refused)
    assert [not_started in brief for *_, brief in _look(WorkLedgerProbe(budget=_Budget()))] == [
        True
    ]
    assert [row.item_id for row in _needs_you()] == [not_started]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_folder_that_is_none_holds_no_record() -> None:
    _bound("chat-w0")
    work_ledger.note_undelivered("chat-w0", "work_report")
    folder = work_ledger.undelivered_dir()
    shutil.rmtree(folder)
    folder.write_text("not a folder", encoding="utf-8")
    assert _look(WorkLedgerProbe(budget=_Budget())) == []
    assert _as_main(lambda: _look(WorkLedgerProbe(budget=_Budget()))) == []


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_worker_key_no_file_can_be_named_for_has_no_record() -> None:
    not_started, odd = _bound("chat-w0"), _bound("chat-w1")
    work_ledger.note_undelivered("chat-w0", work_ledger.NOT_STARTED)
    # The ledger refuses such a key, so only an item file another program wrote has one.
    path = work_ledger.item_path(CONDUCTOR, odd)
    stored = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**stored, "worker_session_key": "chat-\ud800"}), encoding="utf-8")
    said = _look(WorkLedgerProbe(budget=_Budget()))
    assert [not_started in brief for _key, _weight, brief in said] == [True]
    assert said == _as_main(lambda: _look(WorkLedgerProbe(budget=_Budget())))
    assert [row.item_id for row in _needs_you()] == [not_started]
    assert _needs_you() == _as_main(_needs_you)
