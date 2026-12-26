"""A process table that cannot be listed is not an unused pod HOME (#57446).

``home_liveness.proc_links`` answered ``[]`` when listing ``/proc`` failed, so every
caller that deletes a HOME on "nothing uses it" would delete one it never looked at.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kiro_crew import gateway_lock
from kiro_crew.pod import home_liveness
from kiro_crew.pod import runtime as rt


@pytest.fixture
def unlisted_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    real = home_liveness.os.listdir

    def listdir(path):
        if path == "/proc":
            raise OSError(24, "Too many open files")
        return real(path)

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(home_liveness.os, "listdir", listdir)
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(
        gateway_lock,
        "lock_holder",
        lambda home: gateway_lock.LockHolder(pid=None, alive=False, source="none"),
    )


def test_a_failed_listing_is_not_an_empty_one(tmp_path: Path, unlisted_proc: None) -> None:
    assert home_liveness.proc_links() is None
    blocker = home_liveness.reclaim_blocker(tmp_path, home_liveness.proc_links())
    assert blocker is not None and "process table" in blocker
    assert home_liveness.reclaim_blocker(tmp_path, []) is None


def test_prune_and_the_orphan_listing_keep_the_home(tmp_path: Path, unlisted_proc: None) -> None:
    assert home_liveness.unused([tmp_path]) == []


def test_a_platform_without_proc_still_reads_as_nothing_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert home_liveness.proc_links() == []
