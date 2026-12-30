"""A tombstone the shutdown drain clears keeps the run's ending for the next write.

``clear_tombstone`` re-admits a run to orphan recovery when its report was
cancelled at shutdown; the tombstone that recovery writes carries no outcome, so
it must still carry the stopped outcome and the leaked-process flag.
Every test keeps its state under tmp_path.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew import subagent_persistence as sp
from kiro_crew import subagent_persistence_tombstones as st


@pytest.fixture(autouse=True)
def _pinned_paths(tmp_path, _floor_monkeypatch):
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


def _run(agent_id: str):
    sp.create_agent_folder(agent_id, task="t", agent="kirocrew", parent_session="chat-1-1")
    d = sp._agent_dir(agent_id)
    (d / "result.txt").write_text("partial\n")
    return d


def _ids(rows: list[dict]) -> list[str]:
    return [row.get("id", "") for row in rows]


def test_a_cleared_stopped_and_leaked_run_keeps_its_ending_after_recovery():
    d = _run("stop0001")
    st.write_tombstone(
        "stop0001",
        cause="stopped",
        recovery_action="none",
        outcome="stopped",
        leaked_process=True,
        taskq_attempt=2,
    )
    died = json.loads((d / "tombstone.json").read_text())["died"]

    assert st.clear_tombstone("stop0001") is True
    assert "stop0001" in _ids(st.list_orphans()), "the clear must re-admit the run"

    # What orphan recovery writes: no outcome of its own.
    st.write_tombstone("stop0001", cause="gateway_restart", recovery_action="partial")
    tombstone = json.loads((d / "tombstone.json").read_text())
    assert tombstone["outcome"] == "stopped"
    assert tombstone["leaked_process"] is True
    assert tombstone["taskq_attempt"] == 2
    assert tombstone["died"] == died
    assert sp.classify_persisted_ending(d)[0] == "stopped"
    assert "stop0001" in _ids(st.list_leaked_processes())
    assert not (d / st._CLEARED_TOMBSTONE).exists(), "the carried record is consumed"


def test_an_explicit_outcome_still_wins_over_a_cleared_one():
    d = _run("stop0002")
    st.write_tombstone("stop0002", cause="stopped", recovery_action="none", outcome="stopped")
    st.clear_tombstone("stop0002")

    st.write_tombstone(
        "stop0002", cause="gateway_restart", recovery_action="delivered", outcome="completed"
    )
    tombstone = json.loads((d / "tombstone.json").read_text())
    assert tombstone["outcome"] == "completed"
    assert "leaked_process" not in tombstone


def test_clearing_a_run_with_no_tombstone_changes_nothing():
    d = _run("stop0003")
    assert st.clear_tombstone("stop0003") is False
    assert not (d / st._CLEARED_TOMBSTONE).exists()

    st.write_tombstone("stop0003", cause="gateway_restart", recovery_action="partial")
    assert "outcome" not in json.loads((d / "tombstone.json").read_text())


def test_clearing_routes_the_rename_through_the_windows_sharing_retry(monkeypatch):
    d = _run("stop0004")
    st.write_tombstone("stop0004", cause="stopped", recovery_action="none")
    retries = []

    def _retry(operation, source, destination, **kwargs):
        retries.append((source, destination, kwargs))
        operation(source, destination)

    monkeypatch.setattr(aw, "_retry_sharing_window", _retry)

    assert st.clear_tombstone("stop0004") is True
    assert retries == [(d / "tombstone.json", d / st._CLEARED_TOMBSTONE, {"clear_read_only": True})]
    assert not (d / "tombstone.json").exists()
    assert (d / st._CLEARED_TOMBSTONE).exists()


def test_a_rewrite_over_an_unreadable_tombstone_warns_once(caplog):
    """The unreadable record's ending is still lost, now with one WARNING per process."""
    d = _run("stop0005")
    with caplog.at_level(logging.WARNING, logger=st.logger.name):
        st.write_tombstone("stop0005", cause="stopped", recovery_action="none", outcome="stopped")
        st.write_tombstone("stop0005", cause="delivered", recovery_action="none")
        for _ in range(2):
            (d / "tombstone.json").write_text("{not json", encoding="utf-8")
            st.write_tombstone("stop0005", cause="gateway_restart", recovery_action="partial")
    assert [r.getMessage() for r in caplog.records if r.name == st.logger.name] == [
        "tombstone replaced without its prior outcome"
    ]
    assert "outcome" not in json.loads((d / "tombstone.json").read_text())


def _hold_tombstone(monkeypatch, path, denied_reads: int) -> list[int]:
    """Deny the first *denied_reads* reads of *path* as a Windows sharing violation."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    real = Path.read_bytes
    reads = [0]

    def read_bytes(self):
        if self == path:
            reads[0] += 1
            if reads[0] <= denied_reads:
                raise PermissionError(32, "The process cannot access the file")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return reads


def test_a_delivery_over_a_briefly_held_tombstone_keeps_its_ending(monkeypatch, caplog):
    d = _run("hold0001")
    st.write_tombstone(
        "hold0001",
        cause="stopped",
        recovery_action="none",
        outcome="stopped",
        leaked_process=True,
        taskq_attempt=3,
    )
    died = json.loads((d / "tombstone.json").read_text())["died"]
    reads = _hold_tombstone(monkeypatch, d / "tombstone.json", denied_reads=2)

    with caplog.at_level(logging.WARNING, logger=st.logger.name):
        st.mark_delivered("hold0001")
    assert reads[0] == 3
    tombstone = json.loads((d / "tombstone.json").read_text())
    assert tombstone["cause"] == "delivered"
    assert tombstone["outcome"] == "stopped"
    assert tombstone["leaked_process"] is True
    assert tombstone["taskq_attempt"] == 3
    assert tombstone["died"] == died
    assert not [r for r in caplog.records if r.name == st.logger.name]


def test_a_hold_outlasting_the_retry_window_still_warns(monkeypatch, caplog):
    d = _run("hold0002")
    st.write_tombstone("hold0002", cause="stopped", recovery_action="none", outcome="stopped")
    reads = _hold_tombstone(monkeypatch, d / "tombstone.json", denied_reads=10**6)

    with caplog.at_level(logging.WARNING, logger=st.logger.name):
        st.mark_delivered("hold0002")
    assert reads[0] == aw._REPLACE_MAX_ATTEMPTS
    assert [r.getMessage() for r in caplog.records if r.name == st.logger.name] == [
        "tombstone replaced without its prior outcome"
    ]


def test_a_write_with_its_own_outcome_reads_no_prior_tombstone(monkeypatch):
    d = _run("hold0003")
    st.write_tombstone("hold0003", cause="stopped", recovery_action="none", outcome="stopped")
    reads = _hold_tombstone(monkeypatch, d / "tombstone.json", denied_reads=0)

    st.mark_delivered("hold0003", outcome="completed")
    assert reads[0] == 0
    assert json.loads((d / "tombstone.json").read_text())["outcome"] == "completed"
