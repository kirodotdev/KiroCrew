"""``_gate_runs.py``: gates run side by side without filling the machine.

Each test gives the scheduler gates whose bodies record what else was running, so the
limits are checked on what ran together and not on what the scheduler planned.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr" / "scripts"

runs = load_skill_script("prepare_pr_gate_runs_under_test", SCRIPTS / "_gate_runs.py")


class _Record:
    """Runs gates and keeps, for each one, the ids that ran at the same moment."""

    def __init__(self, results: dict[str, str] | None = None) -> None:
        self.results = results or {}
        self.lock = threading.Lock()
        self.active: set[str] = set()
        self.beside: dict[str, set[str]] = {}
        self.order: list[str] = []
        self.threads: dict[str, int] = {}

    def __call__(self, gate: dict, threads: int) -> tuple[str, str]:
        name = gate["id"]
        with self.lock:
            self.order.append(name)
            self.threads[name] = threads
            self.active.add(name)
            for running in self.active:
                self.beside.setdefault(running, set()).update(self.active - {running})
        time.sleep(0.02)
        with self.lock:
            self.active.discard(name)
        return self.results.get(name, "pass"), ""


def _run(gates: list[dict], record: _Record, **limits) -> dict:
    limits = {"slots": 4, "room_mb": 10_000, **limits}
    return runs.run_all(gates, record, lambda gate, done: None, **limits)


def test_every_gate_runs_and_reports_once_even_when_one_fails() -> None:
    record = _Record({"b": "fail"})
    seen: list[tuple[str, str]] = []
    done = runs.run_all(
        [{"id": name} for name in "abc"],
        record,
        lambda gate, result: seen.append((gate["id"], result.status)),
        slots=2,
        room_mb=10_000,
    )
    assert sorted(seen) == [("a", "pass"), ("b", "fail"), ("c", "pass")]
    assert {name: result.status for name, result in done.items()} == dict(seen)


def test_two_large_gates_never_share_the_memory_one_of_them_needs() -> None:
    record = _Record()
    gates = [{"id": "tsc", "mem_mb": 3700}, {"id": "mypy", "mem_mb": 4800}, {"id": "small"}]
    _run(gates, record, room_mb=6000)
    assert "mypy" not in record.beside["tsc"]
    assert set(record.order) == {"tsc", "mypy", "small"}


def test_the_processors_the_running_gates_keep_busy_stay_within_the_slots() -> None:
    record = _Record()
    gates = [{"id": "wide", "threads": 4}, {"id": "a"}, {"id": "b"}]
    _run(gates, record, slots=4)
    assert record.beside["wide"] == set()


def test_a_gate_wider_than_the_machine_gets_what_the_machine_has() -> None:
    record = _Record()
    _run([{"id": "wide", "threads": 8}], record, slots=2)
    assert record.threads == {"wide": 2}


def test_a_gate_waits_for_the_one_it_needs_and_is_blocked_when_that_one_fails() -> None:
    gates = [{"id": "tsc", "needs": "install", "slow": "100 s"}, {"id": "install"}]
    record = _Record()
    assert _run(gates, record)["tsc"].status == "pass"
    assert record.order == ["install", "tsc"]

    record = _Record({"install": "fail"})
    done = _run(gates, record)
    assert done["tsc"].status == "blocked" and "install" in done["tsc"].tail
    assert record.order == ["install"]


def test_a_gate_that_needs_one_this_run_left_out_still_runs() -> None:
    record = _Record()
    assert _run([{"id": "tsc", "needs": "install"}], record)["tsc"].status == "pass"


def test_a_gate_that_runs_alone_starts_after_every_other_one_ended() -> None:
    record = _Record()
    _run([{"id": "tests", "alone": True, "slow": "600 s"}, {"id": "a"}, {"id": "b"}], record)
    assert record.order[-1] == "tests" and record.beside["tests"] == set()


@pytest.mark.parametrize(("room_mb", "beside"), [(15_000, True), (14_000, False)])
def test_the_alone_gate_starts_beside_a_background_one_when_the_memory_allows(
    room_mb, beside
) -> None:
    """mypy takes minutes on one processor, so waiting for it only makes the run longer."""
    gates = [
        {"id": "tests", "alone": True},
        {"id": "mypy", "background": True, "mem_mb": 4800, "slow": "250 s"},
        {"id": "quick"},
    ]
    tests_started = threading.Event()

    def run_one(gate: dict, threads: int) -> tuple[str, str]:
        if gate["id"] == "tests":
            tests_started.set()
        if gate["id"] == "mypy" and beside:
            tests_started.wait(FALLBACK_TIMEOUT_SECS)
        met = gate["id"] == "mypy" and tests_started.is_set()
        return "pass", "beside the tests" if met else ""

    done = runs.run_all(gates, run_one, lambda gate, result: None, slots=4, room_mb=room_mb)
    assert [result.status for result in done.values()] == ["pass"] * 3
    assert bool(done["mypy"].tail) is beside


def test_a_wide_gate_does_not_wait_for_the_narrow_ones() -> None:
    """black takes a second and is the usual finding; behind mypy it reported minutes later."""
    record = _Record()
    gates = [{"id": "mypy", "slow": "250 s"}, {"id": "a"}, {"id": "black", "threads": 4}]
    _run(gates, record, slots=4)
    assert record.order[0] == "black"


def test_the_longest_gate_starts_first() -> None:
    record = _Record()
    gates = [{"id": "quick"}, {"id": "slow", "slow": "240.5 s"}, {"id": "mid", "slow": "30 s"}]
    _run(gates, record, slots=1)
    assert record.order == ["slow", "mid", "quick"]


def test_a_gate_larger_than_the_free_memory_is_named_and_the_rest_runs(monkeypatch) -> None:
    monkeypatch.setattr(runs, "free_mb", lambda: 3000)
    record = _Record()
    done = _run([{"id": "mypy", "mem_mb": 4800}, {"id": "a"}], record, room_mb=2400)
    assert done["mypy"].status == "low-memory" and "4800 MB" in done["mypy"].tail
    assert record.order == ["a"]


def test_a_gate_that_fits_the_free_memory_but_not_the_planned_share_runs_by_itself(
    monkeypatch,
) -> None:
    monkeypatch.setattr(runs, "free_mb", lambda: 5000)
    record = _Record()
    done = _run([{"id": "mypy", "mem_mb": 4800}, {"id": "a"}], record, room_mb=4000)
    assert done["mypy"].status == "pass" and record.beside["mypy"] == set()


def test_unknown_free_memory_never_skips_a_gate(monkeypatch) -> None:
    """macOS and Windows have no ``/proc``; there a large gate runs with little beside it."""
    monkeypatch.setattr(runs, "free_mb", lambda: None)
    record = _Record()
    done = runs.run_all(
        [{"id": "mypy", "mem_mb": 90_000}], record, lambda gate, result: None, slots=2
    )
    assert done["mypy"].status == "pass"


@pytest.mark.parametrize(("cpus", "slots"), [(1, 2), (4, 2), (8, 4), (48, 8)])
def test_half_of_the_processors_stay_free(monkeypatch, cpus, slots) -> None:
    monkeypatch.setattr(runs.os, "sched_getaffinity", lambda pid: set(range(cpus)), raising=False)
    assert runs.cpu_slots() == slots


def test_a_container_limit_counts_as_the_free_memory(monkeypatch, tmp_path) -> None:
    """``/proc/meminfo`` shows the host's memory inside a container."""
    group = tmp_path / "box"
    group.mkdir()
    (group / "memory.max").write_text(str(4 * 2**30))
    (group / "memory.current").write_text(str(3 * 2**30))
    (group / "memory.stat").write_text("anon 1\ninactive_file {}\n".format(2**30))
    lines = {
        "/proc/meminfo": ["MemTotal: 64000000 kB", "MemAvailable: 32768000 kB"],
        "/proc/self/cgroup": ["0::/box"],
    }
    read = runs._lines
    monkeypatch.setattr(runs, "CGROUP_ROOT", str(tmp_path))
    monkeypatch.setattr(runs, "_lines", lambda path: lines.get(path) or read(path))
    assert runs.free_mb() == 2048
    (group / "memory.max").write_text("max")
    assert runs.free_mb() == 32_000
