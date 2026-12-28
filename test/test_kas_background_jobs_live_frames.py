"""KAS background jobs, read off frames recorded from a live engine.

The two fixtures under ``test/fixtures/acp_frames/kas/`` were recorded off KAS
0.66.179 (``scripts/capture_kas_jobs.py``): a job started in the background, its
output, its end and the wake turn KAS starts; and a foreground call the client
moved, then a cancel with ``all: true`` and its wake. Every other job test builds
its frames by hand, so these are the ones a change to KAS's wire would fail.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers import background_tasks as routes

_DIR = Path(__file__).parent / "fixtures" / "acp_frames" / "kas"
_SID = "kas-job-session-1"
_JOB = "tooluse_job1"
_CARD = "run_command_tooluse_job1"


def _frames(name: str) -> list[dict[str, Any]]:
    lines = (_DIR / name).read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])["_meta"]
    assert header["recorded"] == "live" and header["agent_version"] == "0.66.179"
    return [json.loads(line) for line in lines[1:] if line.strip()]


def _replay(frames: list[dict[str, Any]]) -> list[tuple[dict[str, Any], JsonRpcMessage, bool]]:
    """Each frame through :func:`jobs.observe_frame`, as the runtime's reader loop does."""
    out = []
    for raw in frames:
        msg = JsonRpcMessage.from_dict(raw)
        out.append((raw, msg, jobs.observe_frame(_SID, msg, "kas-1")))
    return out


def _result(frames: list[dict[str, Any]], key: str) -> dict[str, Any]:
    return next(
        f["result"] for f in frames if isinstance(f.get("result"), dict) and key in f["result"]
    )


def _wake_starts(
    replayed: list[tuple[dict[str, Any], JsonRpcMessage, bool]],
) -> list[JsonRpcMessage]:
    return [
        msg
        for _raw, msg, _job in replayed
        if jobs.starts_wake_turn(msg) and bt.STORE.is_job_wake(_SID, msg)
    ]


def _wake_reasons(frames: list[dict[str, Any]]) -> list[str]:
    """The origin each engine-started chunk names (its turn's first chunk is kept)."""
    reasons = [jobs.wake_reason((f.get("params") or {}).get("update")) for f in frames]
    return [r for r in reasons if r is not None]


@pytest.fixture
def store():
    """The store this test starts with: the suite-wide reset gave every test a cold one."""
    return bt.STORE


def test_a_background_start_its_output_its_end_and_its_wake_read_as_recorded(store):
    frames = _frames("jobs-start-output-end-wake-live.jsonl")
    replayed = _replay(frames)
    task = store.get(_SID, _JOB)
    assert task is not None
    assert (task.backend, task.kind, task.tool_call_id) == (bt.BACKEND_KAS, bt.KIND_SHELL, _CARD)
    assert task.status == bt.STATUS_COMPLETED and task.stop_reason is None
    assert task.started_at and task.ended_at and task.duration_ms is not None
    # The job's update and its card are job frames; nothing else is.
    assert {raw.get("method") for raw, _msg, job in replayed if job} >= {jobs.METHOD_JOB_UPDATE}
    # The output answer is what the output route reads and redacts.
    out = _result(frames, "lines")
    assert out["status"] in bt.STATUSES
    assert routes.redact_lines(out["lines"]) == ["JOB_A_START"]
    # The job's end notification, then the turn KAS starts: one wake, for this job.
    assert len(_wake_starts(replayed)) == 1
    assert _wake_reasons(frames) == [jobs.ORIGIN_JOB_END]


def test_a_moved_call_and_a_cancel_all_read_as_recorded(store):
    frames = _frames("jobs-move-cancel-all-live.jsonl")
    replayed = _replay(frames)
    assert _result(frames, "outcome") == {"outcome": "moved", "jobId": _JOB}
    task = store.get(_SID, _JOB)
    assert task is not None and task.tool_call_id == _CARD
    assert task.status == bt.STATUS_CANCELLED and task.stop_reason == "user"
    # The answer to ``all: true`` is the same shape as one job's, so the route reads it.
    assert routes._cancel_results(_result(frames, "jobs")) == [
        {"job_id": _JOB, "was_running": True, "confirmed": True}
    ]
    # KAS 0.66.179 starts a wake turn for a person's stop too; Crew reads it as one.
    assert len(_wake_starts(replayed)) == 1
    assert _wake_reasons(frames) == [jobs.ORIGIN_JOB_END]


def _capture_script() -> Any:
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "capture_kas_jobs.py"
    spec = importlib.util.spec_from_file_location("capture_kas_jobs_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Lines:
    """A driver whose engine sends *pending* and then nothing more."""

    def __init__(self, kept: list[dict[str, Any]], pending: list[dict[str, Any]]) -> None:
        self.frames = list(kept)
        self._pending = list(pending)

    def pump(self, _deadline: float) -> dict[str, Any] | None:
        if not self._pending:
            return None
        msg = self._pending.pop(0)
        self.frames.append(msg)
        return msg


def _info(kind: str, turn: str = "t-wake") -> dict[str, Any]:
    kiro = {"kind": kind, "turnId": turn}
    return {
        "method": "session/update",
        "params": {"update": {"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}}},
    }


def test_a_capture_cut_before_the_wake_ends_fails_instead_of_writing_a_short_fixture():
    """The recorder waits for a wake turn's start and that turn's own end: an end seen
    before the start (the user's turn) does not count, and a missing end fails."""
    cap = _capture_script()
    start, end = _info("turn_start"), _info("turn_end")
    assert cap.wf._info_kind(start) == "turn_start" and cap.wf._info_kind(end) == "turn_end"
    with pytest.raises(TimeoutError, match="stop wake end"):
        cap._wait_wake(_Lines([end], [start]), float("inf"), 0, "stop wake")
    with pytest.raises(TimeoutError, match="stop wake start"):
        cap._wait_wake(_Lines([], []), float("inf"), 0, "stop wake")
    # Another turn's end after the wake's start is not the wake's own end.
    with pytest.raises(TimeoutError, match="stop wake end"):
        cap._wait_wake(
            _Lines([], [start, _info("turn_end", "t-other")]), float("inf"), 0, "stop wake"
        )
    whole = _Lines([], [start, {"method": "x"}, end])
    cap._wait_wake(whole, float("inf"), 0, "stop wake")
    assert whole.frames[-1] is end


def test_the_capture_allows_only_the_commands_its_prompts_name():
    """Each recorded permission request was for the prompt's own command and is
    allowed once; the same request for any other command is rejected."""
    cap = _capture_script()
    asks = [
        f["params"]
        for name in ("jobs-start-output-end-wake-live.jsonl", "jobs-move-cancel-all-live.jsonl")
        for f in _frames(name)
        if f.get("method") == "session/request_permission"
    ]
    assert len(asks) == 2
    for params in asks:
        kinds = {o["optionId"]: o["kind"] for o in params["options"]}
        assert kinds[cap.permission_option(params)] == "allow_once"
        call = params["toolCall"]
        for other in (
            {**call, "title": "rm -rf ~/projects"},
            # The prompt's marker kept, the command changed: still not the one asked for.
            {**call, "title": call["title"].replace("time.sleep(", "time.sleep(9")},
            {**call, "toolCallId": "write_file_tooluse_job1"},
            {"toolCallId": call["toolCallId"]},
        ):
            assert kinds[cap.permission_option({**params, "toolCall": other})] == "reject_once"


@pytest.mark.skipif(not hasattr(__import__("os"), "fchmod"), reason="POSIX file modes")
def test_a_failed_capture_writes_its_unreduced_frames_for_the_owner_only(tmp_path):
    """The dump a failed capture leaves holds host data: owner-only, an old file included."""
    import stat

    cap = _capture_script()
    raw = tmp_path / "raw.jsonl"
    raw.write_text("old\n", encoding="utf-8")
    raw.chmod(0o644)
    cap._write_owner_only(raw, "{}\n")
    assert raw.read_text(encoding="utf-8") == "{}\n"
    assert stat.S_IMODE(raw.stat().st_mode) == 0o600


def test_a_capture_output_replaces_a_link_instead_of_writing_through_it(tmp_path):
    """A link already at an output name is replaced: its target keeps its contents."""
    cap = _capture_script()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    for name in ("raw.jsonl", "jobs-move-cancel-all-live.jsonl"):
        (out / name).symlink_to(outside)
    cap._write_owner_only(out / "raw.jsonl", "{}\n")
    cap._write_output(out / "jobs-move-cancel-all-live.jsonl", "{}\n", 0o644)
    assert outside.read_text(encoding="utf-8") == "keep\n"
    assert not (out / "raw.jsonl").is_symlink()
    assert (out / "raw.jsonl").read_text(encoding="utf-8") == "{}\n"
    assert sorted(p.name for p in out.iterdir()) == ["jobs-move-cancel-all-live.jsonl", "raw.jsonl"]
