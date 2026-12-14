"""``GET /run`` counts a filed change as kept as soon as it is filed.

The driver emits ``cr_filed`` when it files a draft pull request, and the supervisor
counted it as ``drafted`` at once. ``kept`` came only from the driver's final stats, so
the page read "kept 0, drafted 2" for the whole of a productive run, and a run that
failed after filing recorded "kept 0" beside its drafts.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import runner as R

WAIT_S = 60.0
FILED = ("1", "2")
# A direct commit is kept with no `cr_filed` event, so the driver's own count can be
# higher than the live tally; the final count must be the driver's.
DIRECT_COMMITS = 1


class _Stats:
    cycles = 2
    discovered = 0
    deduped = 0
    gated_out = 0
    not_kept = 0
    kept = len(FILED) + DIRECT_COMMITS
    filed = len(FILED)
    errors = 0
    cost_usd = 0.0


def _filed(fp: str) -> dict[str, Any]:
    return {"cr_filed": {"fp": fp, "cr": f"https://example.invalid/o/r/pull/{fp}", "kind": "bug"}}


class _Driver:
    """Files every change in ``FILED``, parks until released, then ends as scripted."""

    def __init__(self, supervisor: R.RunSupervisor, *, fail_after: bool = False) -> None:
        self.supervisor = supervisor
        self.fail_after = fail_after
        self.filed = threading.Event()
        self.release = threading.Event()

    def run(self, **_kw: Any) -> Any:
        for fp in FILED:
            self.supervisor._on_progress(_filed(fp))
        self.filed.set()
        assert self.release.wait(timeout=WAIT_S)
        if self.fail_after:
            raise RuntimeError("the agent runner died")
        return _Stats()

    def request_stop(self) -> None:
        self.release.set()


def _start(supervisor: R.RunSupervisor, driver: _Driver, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(supervisor, "_build_driver", lambda _cfg: driver)
    supervisor.start({"clone": str(tmp_path / "clone")})
    try:
        assert driver.filed.wait(timeout=WAIT_S)
    except BaseException:
        _finish(supervisor, driver)
        raise


def _finish(supervisor: R.RunSupervisor, driver: _Driver) -> None:
    driver.release.set()
    thread = supervisor._thread
    assert thread is not None
    thread.join(timeout=WAIT_S)
    assert not thread.is_alive()


def test_a_running_run_counts_each_filed_change_as_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = R.RunSupervisor()
    driver = _Driver(supervisor)
    _start(supervisor, driver, monkeypatch, tmp_path)
    try:
        status = supervisor.status()
        assert status["status"] == R.STATUS_RUNNING
        assert (status["kept"], status["drafted"]) == (len(FILED), len(FILED))
    finally:
        _finish(supervisor, driver)


def test_the_final_count_is_the_drivers_not_a_second_tally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = R.RunSupervisor()
    driver = _Driver(supervisor)
    _start(supervisor, driver, monkeypatch, tmp_path)
    _finish(supervisor, driver)
    status = supervisor.status()
    assert status["status"] == R.STATUS_DONE
    assert (status["kept"], status["drafted"]) == (_Stats.kept, len(FILED))


def test_a_run_that_fails_after_filing_keeps_its_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = R.RunSupervisor()
    driver = _Driver(supervisor, fail_after=True)
    _start(supervisor, driver, monkeypatch, tmp_path)
    _finish(supervisor, driver)

    after = R.RunSupervisor().status()
    assert after["status"] == R.STATUS_ERROR
    assert (after["kept"], after["drafted"]) == (len(FILED), len(FILED))
