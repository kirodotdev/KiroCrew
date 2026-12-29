"""Every opener of ``tasks.db`` takes ``agent.task_store_journal_mode``.

The gateway's own store, the Shared Crew admission store and ``kirocrew doctor``
open the one live file, and each open issues ``PRAGMA journal_mode``: an opener that
re-picks the mode flips the file to WAL under the gateway's store, or cannot open it,
since leaving WAL is refused while another connection holds the file. Each test holds
the gateway's store open, as a running gateway does, and reads the file's mode after.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, taskq
from kiro_crew.shared_crew import admission_gate
from kiro_crew.taskq import model
from kiro_crew.taskq import store as store_mod

#: (key, detector answer): each forced mode on a volume the detector would give the other.
_FORCED = [("delete", False), ("wal", None)]
#: (key the gateway booted with, detector answer, key saved since, which waits for a restart).
_PENDING = [("auto", None, "wal"), ("wal", False, "delete")]
_PENDING += [("delete", False, "wal"), ("wal", None, "delete")]


class _Home:
    """A data home, a detector that records each path it is asked about, and the stores
    a test opens, which the fixture closes whatever the test asserted."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.asked, self.opened = root, [], []
        self._monkeypatch = monkeypatch
        monkeypatch.setenv("KIROCREW_HOME", str(root))

    def configure(self, mode: str | None, detected: bool | None) -> None:
        """The key set to *mode* (no config when None); the detector answers *detected*
        (True network, False local, None undecidable)."""
        if mode is not None:
            doc = {"agent": {"task_store_journal_mode": mode}}
            (self.root / "config.json").write_text(json.dumps(doc), encoding="utf-8")

        def _detect(path: Path) -> bool | None:
            self.asked.append(path)
            return detected

        self._monkeypatch.setattr(store_mod, "detect_network_filesystem", _detect)

    def gateway(self, mode: str) -> taskq.TaskStore:
        """The gateway's store, opened as ``taskq_bridge`` opens it, holding one queued row."""
        store = taskq.open_default_store(self.root, import_legacy_records=False, journal_mode=mode)
        self.opened.append(store)
        row = model.TaskRecord(
            id="q-1", kind=model.KIND_SUBAGENT, params={}, session_key="dashboard:c"
        )
        assert store.accept([row]) == ["q-1"]
        return store

    def admission(self) -> taskq.TaskStore:
        work = admission_gate._open_default_store()
        assert work is not None, "the admission store did not open beside the gateway's"
        self.opened.append(work.tasks)
        return work.tasks


@pytest.fixture
def home(tmp_path, monkeypatch):
    opened = _Home(tmp_path, monkeypatch)
    yield opened
    for store in reversed(opened.opened):
        store.close()


def _file_mode(path: Path) -> str:
    """The journal mode *path* is in now, read without setting one."""
    conn = sqlite3.connect(str(path))
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


def _doctor(capsys) -> str:
    cli_doctor._doctor_task_store([])
    return capsys.readouterr().out


@pytest.mark.parametrize(("mode", "detected"), _FORCED)
def test_the_admission_store_opens_tasks_db_in_the_configured_mode(home, mode, detected):
    home.configure(mode, detected)
    gateway = home.gateway(mode)
    assert home.admission().journal_mode == mode, "the admission store picked its own mode"
    assert _file_mode(gateway.path) == mode, "the admission store's open flipped tasks.db"
    assert home.asked == [], "a forced mode still asked the detector"


@pytest.mark.parametrize(("mode", "detected"), _FORCED)
def test_doctor_reads_tasks_db_in_the_configured_mode_and_changes_nothing(
    home, capsys, mode, detected
):
    home.configure(mode, detected)
    gateway = home.gateway(mode)
    before = gateway.count_by_state()
    issues: list[str] = []
    cli_doctor._doctor_task_store(issues)
    out = capsys.readouterr().out
    assert "cannot be opened" not in out, out
    assert f"(journal_mode={mode})" in out and "pending=1" in out, out
    assert issues == [], "doctor listed the configured mode as an issue to fix"
    assert _file_mode(gateway.path) == mode, "doctor's open flipped tasks.db"
    assert gateway.count_by_state() == before, "doctor changed the queue"
    assert home.asked == [], "a forced mode still asked the detector"


@pytest.mark.parametrize(("mode", "detected"), _FORCED)
def test_an_admission_store_that_creates_tasks_db_creates_it_in_the_configured_mode(
    home, mode, detected
):
    home.configure(mode, detected)
    tasks = home.admission()
    assert tasks.journal_mode == mode and _file_mode(tasks.path) == mode
    assert home.asked == [], "a forced mode still asked the detector"


@pytest.mark.parametrize(("booted", "detected", "saved"), _PENDING)
def test_a_key_saved_since_the_gateway_booted_flips_nothing_under_it(
    home, capsys, booted, detected, saved
):
    """The saved value waits for the restart; until then the other openers keep the mode
    the gateway holds the file in, whichever way the detector would answer."""
    home.configure(saved, detected)
    gateway = home.gateway(booted)
    held = gateway.journal_mode
    assert held != saved
    assert home.admission().journal_mode == held, "the admission store took the pending key"
    out = _doctor(capsys)
    assert "cannot be opened" not in out and f"(journal_mode={held})" in out, out
    assert f"not the configured {saved}" in out, "doctor did not say why it kept the mode"
    assert _file_mode(gateway.path) == held, "an opener flipped tasks.db under the gateway"


def test_an_admission_store_opened_before_the_gateways_takes_the_key_the_gateway_will(home):
    """At the restart that applies a changed key, nothing orders the two opens."""
    home.configure("delete", None)
    taskq.TaskStore(taskq.TaskStore.default_path(home.root), network_fs=False).open().close()
    assert home.admission().journal_mode == "delete", "the admission store kept the old mode"
    assert home.gateway("delete").journal_mode == "delete", "the gateway's store did not open"


def test_a_key_saved_between_the_two_boot_reads_leaves_both_stores_in_one_mode(home):
    """The gateway read ``delete`` at boot, ``wal`` was saved, then the admission store
    opened first: the gateway's store takes the mode the file is held in."""
    home.configure("wal", None)
    taskq.TaskStore(taskq.TaskStore.default_path(home.root), network_fs=False).open().close()
    admission = home.admission()
    gateway = home.gateway("delete")
    assert gateway.journal_mode == admission.journal_mode == "wal"
    assert _file_mode(gateway.path) == "wal"


def test_a_gateway_store_reopened_beside_the_admission_store_keeps_its_mode(home):
    """A reopen reads the key again; with the admission store holding the file, a value
    saved since still waits for the restart."""
    home.configure("wal", False)
    first = home.gateway("delete")
    home.admission()
    first.close()
    again = taskq.open_default_store(home.root, import_legacy_records=False, journal_mode="wal")
    home.opened.append(again)
    assert again.journal_mode == "delete" and _file_mode(again.path) == "delete"


@pytest.mark.parametrize(("mode", "detected"), _FORCED)
def test_doctor_on_an_empty_tasks_db_takes_the_configured_mode(home, capsys, mode, detected):
    """SQLite reads a zero-byte file as a database in DELETE, yet nothing set its mode."""
    home.configure(mode, detected)
    path = taskq.TaskStore.default_path(home.root)
    path.parent.mkdir(parents=True)
    path.touch()
    assert f"(journal_mode={mode})" in _doctor(capsys)
    assert _file_mode(path) == mode and home.asked == []


def test_doctor_with_the_key_back_at_auto_moves_nothing_into_wal_under_the_gateway(home, capsys):
    """The gateway booted with ``delete``, the key is unset again and the detector now
    says local: doctor detects, and the file stays in the mode the gateway holds it in."""
    home.configure(None, False)
    gateway = home.gateway("delete")
    out = _doctor(capsys)
    assert "cannot be opened" not in out and "(journal_mode=delete)" in out, out
    assert home.asked, "doctor skipped the detection"
    assert _file_mode(gateway.path) == "delete", "doctor flipped tasks.db to WAL under the gateway"


def test_doctor_with_the_key_at_auto_takes_wal_on_an_empty_tasks_db(home, capsys):
    """A zero-byte file reads as DELETE, yet has no mode a gateway could hold it in:
    with the detector saying local, doctor still takes WAL."""
    home.configure(None, False)
    path = taskq.TaskStore.default_path(home.root)
    path.parent.mkdir(parents=True)
    path.touch()
    assert "(journal_mode=wal)" in _doctor(capsys)
    assert _file_mode(path) == "wal" and home.asked


@pytest.mark.parametrize("detected", [False, None])
def test_with_the_key_unset_every_opener_still_detects(home, capsys, detected):
    """``auto`` is what main does at all three opens: ask the detector, take WAL only
    on a positive local answer."""
    home.configure(None, detected)
    wanted = "wal" if detected is False else "delete"
    gateway = home.gateway("auto")
    assert home.asked and gateway.journal_mode == wanted
    seen = len(home.asked)
    assert home.admission().journal_mode == wanted
    assert len(home.asked) > seen, "the admission store skipped the detection"
    seen = len(home.asked)
    out = _doctor(capsys)
    assert f"(journal_mode={wanted})" in out and "pending=1" in out, out
    assert len(home.asked) > seen, "doctor skipped the detection"
    assert _file_mode(gateway.path) == wanted
