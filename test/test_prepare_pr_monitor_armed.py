"""Tests for the kirocrew-prepare-pr monitor_armed.py loop-arming check.

``monitor_start`` is a stateless session directive: the MCP tool returns "Monitor
loop requested" and the loop is armed later, when the turn's tool result is
consumed. Every drop on that path is silent to the model, so kirocrew-prepare-pr Phase 3
verifies arming against the loop store instead of the reply text -- and these
tests pin the two properties that verification depends on:

- the exit contract (0 armed / 20 not armed / 2 store unreadable), because the
  skill branches on it and a wrong code either strands a PR with nothing polling
  it or declares a loop that does not exist;
- the output allowlist: a persisted loop carries its full re-injected instruction
  (``message``) and ``stop_sentinel_path``, and this script's output lands in a
  chat transcript, so neither may appear in what it prints.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
MONITOR_ARMED = str(
    REPO_ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "monitor_armed.py"
)

#: Stand-in for the sensitive halves of a persisted loop: the instruction text is
#: LLM/user-authored and the sentinel is a local path.
CANARY = "LEAK-CANARY-b3f1"


def _store(**overrides: object) -> dict:
    """A loop store holding one active loop for a PR and one stopped loop."""
    active = {
        "id": "loop-1",
        "slot_key": "chat-1",
        "active": True,
        "cycle_count": 3,
        "max_cycles": 80,
        "idle_secs": 300,
        "next_due_ts": 123.0,
        "message": "Re-poll PR #6712 with pr_status.py " + CANARY,
        "stop_sentinel_path": "/tmp/" + CANARY + "/STOP",
    }
    active.update(overrides)
    stopped = {
        "id": "loop-2",
        "slot_key": "chat-2",
        "active": False,
        "cycle_count": 9,
        "message": "Re-poll PR #999",
    }
    return {"version": 1, "loops": [active, stopped]}


def _write_store(home: Path, payload: object) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "autonudge.json").write_text(json.dumps(payload), encoding="utf-8")


def _run(home: Path, *args: str) -> tuple[int, str]:
    """Run monitor_armed.py against *home*; return (rc, stdout + stderr)."""
    env = dict(os.environ, KIROCREW_HOME=str(home))
    proc = subprocess.run(
        [sys.executable, MONITOR_ARMED, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    return proc.returncode, proc.stdout + proc.stderr


class TestTheExitContract:
    def test_an_active_loop_naming_the_pr_is_armed(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store())
        rc, out = _run(tmp_path, "--pr", "6712")
        assert rc == 0, out
        assert "ARMED" in out

    def test_a_shorter_number_does_not_match_a_longer_one(self, tmp_path: Path) -> None:
        # Without word-boundary anchoring, --pr 671 would match a loop numbered 6712 and
        # report a loop that is driving a different PR.
        _write_store(tmp_path, _store())
        rc, _ = _run(tmp_path, "--pr", "671")
        assert rc == 20

    def test_a_stopped_loop_is_not_armed(self, tmp_path: Path) -> None:
        # active=False is how the service records a loop it has torn down; a
        # stopped loop polls nothing.
        _write_store(tmp_path, _store())
        rc, _ = _run(tmp_path, "--pr", "999")
        assert rc == 20

    def test_no_active_loop_at_all_is_not_armed(self, tmp_path: Path) -> None:
        _write_store(tmp_path, {"version": 1, "loops": []})
        rc, _ = _run(tmp_path, "--pr", "6712")
        assert rc == 20

    def test_an_unfiltered_check_accepts_any_active_loop(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store())
        rc, _ = _run(tmp_path)
        assert rc == 0

    def test_a_missing_store_is_an_environment_error(self, tmp_path: Path) -> None:
        # Nothing has ever armed a loop on this host: exit 2, which the skill
        # routes to the same wait-loop fallback as 20 rather than to "armed".
        rc, _ = _run(tmp_path, "--pr", "6712")
        assert rc == 2

    def test_a_corrupt_store_is_an_environment_error(self, tmp_path: Path) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        (tmp_path / "autonudge.json").write_text("{not json", encoding="utf-8")
        rc, _ = _run(tmp_path, "--pr", "6712")
        assert rc == 2

    def test_a_bare_list_store_is_still_read(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store()["loops"])
        rc, _ = _run(tmp_path, "--pr", "6712")
        assert rc == 0


class TestTheOutputCarriesNoLoopPayload:
    def test_the_text_report_omits_the_message_and_sentinel(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store())
        rc, out = _run(tmp_path, "--pr", "6712")
        assert rc == 0
        assert CANARY not in out
        assert "cycle_count=3" in out  # the status fields the caller does need

    def test_the_json_report_is_a_projection_not_the_stored_loop(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store())
        rc, out = _run(tmp_path, "--pr", "6712", "--json")
        assert rc == 0
        assert CANARY not in out
        payload = json.loads(out)
        assert payload["armed"] is True
        emitted = set(payload["loops"][0])
        assert "message" not in emitted
        assert "stop_sentinel_path" not in emitted
        assert {"id", "slot_key", "cycle_count"} <= emitted

    def test_an_unmatched_check_reports_only_a_count(self, tmp_path: Path) -> None:
        _write_store(tmp_path, _store())
        rc, out = _run(tmp_path, "--pr", "4242", "--json")
        assert rc == 20
        assert CANARY not in out
        assert json.loads(out) == {"armed": False, "active_loops": 1}


def _load_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("monitor_armed_under_test", MONITOR_ARMED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestABrieflyHeldStore:
    """On Windows a sharing or lock violation is waited out, not read as NOT armed."""

    def _refusing_open(self, module, refusals: int):
        real_open = open
        calls = {"n": 0}

        def fake_open(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] <= refusals:
                raise PermissionError(13, "Permission denied")
            return real_open(*args, **kwargs)

        return fake_open, calls

    def test_a_windows_open_refused_for_a_moment_is_retried(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _write_store(tmp_path, _store())
        module = _load_script()
        fake_open, calls = self._refusing_open(module, refusals=2)
        monkeypatch.setattr(module, "open", fake_open, raising=False)
        monkeypatch.setattr(module, "_WINDOWS", True)
        monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _secs: None))

        loops = module.load_loops(tmp_path / "autonudge.json")

        assert calls["n"] == 3
        assert [lp["id"] for lp in loops] == ["loop-1", "loop-2"]

    def test_a_store_held_past_the_budget_still_raises(self, tmp_path: Path, monkeypatch) -> None:
        _write_store(tmp_path, _store())
        module = _load_script()
        fake_open, calls = self._refusing_open(module, refusals=10**6)
        monkeypatch.setattr(module, "open", fake_open, raising=False)
        monkeypatch.setattr(module, "_WINDOWS", True)
        monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _secs: None))

        try:
            module.load_loops(tmp_path / "autonudge.json")
        except PermissionError:
            pass
        else:
            raise AssertionError("a store held past the budget must still be unreadable")
        assert calls["n"] == module._READ_ATTEMPTS

    def test_off_windows_a_permission_error_is_not_retried(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _write_store(tmp_path, _store())
        module = _load_script()
        fake_open, calls = self._refusing_open(module, refusals=1)
        monkeypatch.setattr(module, "open", fake_open, raising=False)
        monkeypatch.setattr(module, "_WINDOWS", False)

        try:
            module.load_loops(tmp_path / "autonudge.json")
        except PermissionError:
            pass
        else:
            raise AssertionError("POSIX: a permission error is a real access fault")
        assert calls["n"] == 1


def _write_loop_job(home: Path, *, enabled: bool = True, replaced: bool = False) -> None:
    """A plain dashboard loop on the quiet-time schedule, as the gateway stores one."""
    store = home / "channel-host" / "scheduling-store"
    (store / "cron-store").mkdir(parents=True, exist_ok=True)
    target = "wakes-loop:" + json.dumps(["chat-7", "dashboard_chat-7", "2026-12-30T00:00:00"])
    job = {
        "id": "job-1",
        "enabled": enabled,
        "target_session_key": target,
        "message": "Re-poll PR #6712 " + CANARY,
        "schedule": {"kind": "every", "every_secs": 300},
    }
    (store / "cron-store" / "crons.json").write_text(
        json.dumps({"version": 1, "jobs": [job]}), encoding="utf-8"
    )
    row = {"loop_id": "loop-7", "max_cycles": 24, "replaced": replaced}
    (store / "loops.json").write_text(json.dumps({"job-1": row}), encoding="utf-8")
    (store / "idle.json").write_text(json.dumps({"job-1": {"end": 1.0, "wakes": 4}}))


class TestALoopOnTheQuietTimeSchedule:
    """A plain dashboard loop runs as a loop job: its old row, if any, reads stopped
    ``moved_to_schedule``. Reading ``autonudge.json`` alone would say nothing is armed and
    send the agent to arm a second loop."""

    def test_a_loop_job_naming_the_pr_is_armed(self, tmp_path: Path) -> None:
        moved = _store(active=False, stopped_reason="moved_to_schedule")
        _write_store(tmp_path, moved)
        _write_loop_job(tmp_path)
        rc, out = _run(tmp_path, "--pr", "6712", "--json")
        assert rc == 0, out
        (loop,) = json.loads(out)["loops"]
        assert (loop["id"], loop["slot_key"], loop["cycle_count"]) == ("loop-7", "chat-7", 4)
        assert CANARY not in out

    def test_a_loop_job_with_no_auto_nudge_store_is_armed(self, tmp_path: Path) -> None:
        _write_loop_job(tmp_path)
        rc, out = _run(tmp_path, "--pr", "6712")
        assert rc == 0, out

    def test_a_stopped_or_replaced_loop_job_is_not_armed(self, tmp_path: Path) -> None:
        _write_loop_job(tmp_path, enabled=False)
        assert _run(tmp_path, "--pr", "6712")[0] == 20
        _write_loop_job(tmp_path, replaced=True)
        assert _run(tmp_path, "--pr", "6712")[0] == 20
