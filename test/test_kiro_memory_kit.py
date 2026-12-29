"""The Kiro Memory RFC's §9 kit: a failed call is never timed, every step carries
the run's id, and what the engine answered is recorded as it answered it.

The kit lives under ``docs/request-for-change/assets/kiro-memory-source/`` and
is loaded by path; a stand-in engine replaces ``kiro-cli``, so nothing is sent.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from kiro_crew.testing.clock import ManualClock

KIT = (
    Path(__file__).resolve().parent.parent
    / "docs"
    / "request-for-change"
    / "assets"
    / "kiro-memory-source"
)


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"kiro_memory_kit_{name}", KIT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe_mod = _load("kiro_memory_probe")
TIMEOUT: dict[str, Any] = {"timeout": True}


class StandInEngine:
    """Answers each method from a script; a listed call index times out."""

    def __init__(
        self,
        *,
        fail: dict[str, set[int]] | None = None,
        cloud_state: str | None = None,
        sync: str = "idle",
        refuse_writes: bool = False,
        create_without_id: bool = False,
        refuse_deletes: bool = False,
    ) -> None:
        self.fail = fail or {}
        self.cloud_state = cloud_state
        self.sync = sync
        self.refuse_writes = refuse_writes
        self.create_without_id = create_without_id
        self.refuse_deletes = refuse_deletes
        self.count: dict[str, int] = {}
        self.notices: list[dict[str, Any]] = []
        self.sent = self.count

    def call(self, method: str, params: dict[str, Any]) -> tuple[float, dict[str, Any]]:
        n = self.count[method] = self.count.get(method, 0) + 1
        if n in self.fail.get(method, set()):
            return 60000.0, TIMEOUT
        if method == "initialize":
            return 1.0, {"result": {}}
        if method == "_kiro/memory/list":
            entry: dict[str, Any] = {"id": "m1", "title": probe_mod.TEST_PREFIX + "a"}
            if self.cloud_state:
                entry["_meta"] = {"kiro": {"cloudState": self.cloud_state}}
            return 3.0, {"result": {"memories": [entry], "total": 1}}
        if method == "_kiro/memory/create":
            if self.create_without_id:
                return 5.0, {"result": {"memory": {"id": f"w{n}"}}}
            if "write-" in params.get("title", "") and not self.refuse_writes:
                return 5.0, {"result": {"id": f"w{n}"}}
            if "fact-global" in params.get("title", ""):
                return 5.0, {"result": {"id": f"a{n}"}}
            return 2.0, {
                "error": {
                    "code": -32602,
                    "message": "refused",
                    "data": {"reason": "cloudUnavailable"},
                }
            }
        if method == "_kiro/memory/delete" and self.refuse_deletes:
            return 7.0, {"error": {"code": -32603, "message": "refused"}}
        if method in ("_kiro/memory/update", "_kiro/memory/delete"):
            return 7.0, {"result": {}}
        return 1.0, {"result": {"memory": {"updatedAt": str(n)}, "state": self.sync}}

    def stop(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _probe_clock(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # A clock on the probe's own `time` binding: page walks read a fixed time, sleeps return at once.
    ManualClock().install(_floor_monkeypatch, probe_mod)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    engine: StandInEngine,
    *,
    write_pass: bool = False,
    label: str = "n100",
) -> dict[str, Any]:
    monkeypatch.setattr(probe_mod, "Engine", lambda cli, timeout: engine)
    # The probe's own argument parser, so the stand-in runs with the kit's defaults.
    ns = probe_mod.parse_args(
        ["--run", "--run-id", "r1", "--label", label, "--repeat", "4"]
        + (["--write-pass"] if write_pass else [])
    )
    result: dict[str, Any] = {}
    probe_mod.probe(ns, result)
    return result


def test_failed_reads_are_counted_not_timed(monkeypatch: pytest.MonkeyPatch) -> None:
    # list call 1 is list_first; calls 2.. are the repeats. get 1..4 are the repeats.
    run = _run(
        monkeypatch,
        StandInEngine(
            fail={
                "_kiro/memory/list": {3},
                "_kiro/memory/get": {2, 4},
                "_kiro/memory/getSyncStatus": {2},
            }
        ),
    )
    assert run["timings_failed"] == {
        "list_100": 1,
        "list_all_pages": 1,
        "get": 2,
        "getSyncStatus": 1,
    }
    assert run["timings_ms"]["list_100"] == {"n": 3, "p50": 3.0, "p95": 3.0, "max": 3.0}
    assert run["timings_ms"]["list_all_pages"] == {"n": 3, "p50": 3.0, "p95": 3.0, "max": 3.0}
    assert run["timings_ms"]["get"] == {"n": 2, "p50": 1.0, "p95": 1.0, "max": 1.0}


def test_failed_writes_are_counted_not_timed(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(
        monkeypatch,
        StandInEngine(fail={"_kiro/memory/update": {2}}),
        write_pass=True,
        label="write-sync-on",
    )
    wp = run["write_pass"]
    assert wp["timings_failed"] == {"update_ms": 1}
    assert wp["timings_ms"]["update_ms"] == {"n": 3, "p50": 7.0, "p95": 7.0, "max": 7.0}


def test_the_readme_reseed_carries_the_run_id_and_its_own_label() -> None:
    readme = (KIT / "README.md").read_text(encoding="utf-8")
    reseed = re.search(r"`(python3 kiro_memory_probe\.py [^`]*--seed 100[^`]*)`", readme)
    assert reseed is not None
    ns = probe_mod.parse_args(reseed.group(1).replace('"$RUN"', "run-a").split()[2:])
    assert ns.run_id == "run-a" and ns.label not in ("", "seed")


def test_a_run_without_a_run_id_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        probe_mod.parse_args(["--run", "--run-id", "", "--label", "n100"])
    assert exc.value.code == 2
    assert "--run needs --run-id" in capsys.readouterr().err


def test_a_hyphenated_sync_state_is_kept_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(monkeypatch, StandInEngine(sync="not-configured"), label="first-call")
    assert run["sync_status_first"]["value"]["state"] == "not-configured"


def test_a_refusal_keeps_the_engine_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(monkeypatch, StandInEngine(), write_pass=True, label="write-sync-on")
    assert run["write_pass"]["refusals"]["title-shape"]["data"] == {"reason": "cloudUnavailable"}


def test_a_create_answered_without_an_id_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(
        monkeypatch, StandInEngine(create_without_id=True), write_pass=True, label="write-sync-off"
    )
    wp = run["write_pass"]
    assert {t["create"]["outcome"] for t in wp["round_trips"]} == {"ok_no_id"}
    assert wp["timings_failed"] == {"create_ms": 4}
    assert all("update" not in t for t in wp["round_trips"])


def test_an_accepted_probe_records_whether_its_cleanup_worked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ok = _run(monkeypatch, StandInEngine(), write_pass=True, label="write-sync-off")
    assert ok["write_pass"]["refusals"]["fact-global"]["cleanup"] == "ok"
    bad = _run(monkeypatch, StandInEngine(refuse_deletes=True), write_pass=True, label="w")
    assert bad["write_pass"]["refusals"]["fact-global"]["cleanup"] == "error"
