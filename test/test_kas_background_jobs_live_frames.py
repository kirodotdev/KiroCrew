"""KAS background jobs, read off frames recorded from a live engine.

The fixtures under ``test/fixtures/acp_frames/kas/`` were recorded off KAS 0.66.179
(``scripts/capture_kas_jobs.py`` drives each case): a job started in the background,
its output, its end and the wake turn KAS starts; a foreground call the client moved,
then a cancel with ``all: true`` and its wake; a turn cancelled before it read a job's
end notice, and the turn KAS then starts for it; a silent job KAS checks in on, then
that job's end; and a turn that reads a job's end notice itself. Every other job test builds its frames by hand, so these are the
ones a change to KAS's wire would fail.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_kas_background_jobs import _collect, _feed, _kas_runtime, _stop

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers import background_tasks as routes
from kiro_crew.testing.wait import async_wait_until, await_until

_BACKGROUND = "jobs-start-output-end-wake-live.jsonl"
_MOVED = "jobs-move-cancel-all-live.jsonl"
_CANCELLED_TURN = "jobs-cancelled-turn-rewake-live.jsonl"
_CHECK_IN = "jobs-check-in-then-end-live.jsonl"
_READ_IN_TURN = "jobs-end-read-in-turn-live.jsonl"
_FIXTURES = (_BACKGROUND, _MOVED, _CANCELLED_TURN, _CHECK_IN, _READ_IN_TURN)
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
    frames = _frames(_BACKGROUND)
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
    frames = _frames(_MOVED)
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


def _info_kind(raw: dict[str, Any]) -> str | None:
    update = (raw.get("params") or {}).get("update") or {}
    return ((update.get("_meta") or {}).get("kiro") or {}).get("kind")


def _is_wake_start(raw: dict[str, Any]) -> bool:
    return jobs.starts_wake_turn(JsonRpcMessage.from_dict(raw))


def _is_model_output(raw: dict[str, Any]) -> bool:
    update = (raw.get("params") or {}).get("update") or {}
    return update.get("sessionUpdate") in {
        "agent_message_chunk",
        "agent_thought_chunk",
        "tool_call",
    }


def _notices(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``_meta.kiro.notification`` of each notification row, as KAS sent it."""
    kiros = [
        (((f.get("params") or {}).get("update") or {}).get("_meta") or {}).get("kiro") or {}
        for f in frames
    ]
    return [kiro["notification"] for kiro in kiros if "notification" in kiro]


def _until_the_wake(frames: list[dict[str, Any]]) -> tuple[list[Any], list[Any]]:
    """*frames* before the first turn KAS started itself, and from that turn on."""
    start = next(n for n, raw in enumerate(frames) if _is_wake_start(raw))
    return frames[:start], frames[start:]


def test_the_turn_kas_starts_for_a_notice_a_cancelled_turn_left_unread_is_the_jobs(store):
    before, wake = _until_the_wake(_frames(_CANCELLED_TURN))
    # The only row is the one KAS held for the cancelled turn: its own turn brings none.
    assert [n.get("bufferOnly") for n in _notices(before)] == [True] and not _notices(wake)
    _replay(before)
    assert len(_wake_starts(_replay(wake))) == 1
    assert _wake_reasons(wake) == [jobs.ORIGIN_JOB_END]
    store.take_wake(_SID)
    assert store.wake_origin(_SID) == {"reason": jobs.ORIGIN_JOB_END, "task_id": _JOB}


def test_the_agent_heard_of_the_job_once_the_model_answers_in_the_turn_after_the_cancel(store):
    before, wake = _until_the_wake(_frames(_CANCELLED_TURN))
    _replay(before)
    # KAS held the notice for the cancelled turn, which never read it.
    assert store.end_heard(_SID, _JOB) is False and store.notes_pending(_SID) is True
    answered = next(n for n, f in enumerate(wake) if _is_model_output(f))
    _replay(wake[:answered])
    assert store.end_heard(_SID, _JOB) is False
    _replay(wake[answered : answered + 1])
    assert store.end_heard(_SID, _JOB) is True and store.notes_pending(_SID) is False


def test_a_check_in_and_the_jobs_later_end_each_open_a_turn_of_their_own(store):
    frames = _frames(_CHECK_IN)
    check_in, end = _notices(frames)
    # A check-in's row has no job field: the notice's id names the job.
    assert "jobId" not in check_in and end["jobId"] == _JOB
    assert check_in["notifyId"] == f"notify-job-{_JOB}-check-in-1"
    replayed = _replay(frames)
    assert len(_wake_starts(replayed)) == 2
    # KAS gives both turns the same reason; the store tells them apart.
    assert _wake_reasons(frames) == [jobs.ORIGIN_JOB_END] * 2
    store.take_wake(_SID)
    assert store.wake_origin(_SID) == {"reason": jobs.ORIGIN_CHECK_IN, "task_id": None}
    store.take_wake(_SID)
    assert store.wake_origin(_SID) == {"reason": jobs.ORIGIN_JOB_END, "task_id": _JOB}


def test_a_check_in_does_not_tell_the_agent_that_the_job_ended(store):
    frames = _frames(_CHECK_IN)
    ended = next(
        n
        for n, f in enumerate(frames)
        if f.get("method") == jobs.METHOD_JOB_UPDATE and f["params"]["status"] == "completed"
    )
    _replay(frames[:ended])
    assert store.end_heard(_SID, _JOB) is False
    _replay(frames[ended:])
    assert store.end_heard(_SID, _JOB) is True


def test_a_turn_that_reads_a_jobs_end_hears_it_once_the_model_answers(store):
    """KAS announces the notice as it sends the model call; that call can still fail."""
    frames = _frames(_READ_IN_TURN)
    injected = next(n for n, f in enumerate(frames) if _info_kind(f) == "steering_injected")
    _replay(frames[: injected + 1])
    assert store.end_heard(_SID, _JOB) is False and store.notes_pending(_SID) is True

    _replay(frames[injected + 1 : injected + 2])

    assert store.end_heard(_SID, _JOB) is True and store.notes_pending(_SID) is False
    assert not _wake_starts(_replay(frames[injected + 2 :]))


def test_a_wait_is_ended_for_the_notice_of_a_recorded_end_only_while_it_is_unread(store):
    frames = _frames(_READ_IN_TURN)
    held = next(n for n, f in enumerate(frames) if _notices([f]))
    _replay(frames[:held])
    assert store.take_wait_end(_SID, "w1") is False
    _replay(frames[held : held + 1])
    assert store.take_wait_end(_SID, "w1") is True
    _replay(frames[held + 1 :])
    assert store.take_wait_end(_SID, "w2") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,stop_reason,wakes",
    [
        (_BACKGROUND, "end_turn", [("finished", jobs.ORIGIN_JOB_END, _JOB)]),
        (_MOVED, "end_turn", [("stopped", jobs.ORIGIN_JOB_END, _JOB)]),
        (_CANCELLED_TURN, "cancelled", [("GOTIT", jobs.ORIGIN_JOB_END, _JOB)]),
        (
            _CHECK_IN,
            "end_turn",
            [("STILL", jobs.ORIGIN_CHECK_IN, None), ("GOTIT", jobs.ORIGIN_JOB_END, _JOB)],
        ),
        (_READ_IN_TURN, "end_turn", []),
    ],
)
async def test_a_chat_reads_every_turn_kas_started_in_a_recording(store, name, stop_reason, wakes):
    """The recorded lines through the runtime's reader loop: the person's prompt reads its
    own turn, and each turn KAS started after it is handed to the chat as a turn."""
    frames = _frames(name)
    answered = next(n for n, f in enumerate(frames) if "stopReason" in (f.get("result") or {}))
    rt, reader, proc = _kas_runtime()
    queue = KasJobsFrameQueue()
    rt._session_queues[_SID] = queue
    handle = AcpSessionHandle(_SID, queue, rt)
    loop = asyncio.ensure_future(rt._reader_loop())
    read: list[tuple[str, str, str | None]] = []
    try:
        turn = asyncio.Event()
        assert handle.watch_agent_turns(turn.set) is True
        prompt = asyncio.ensure_future(_collect(handle.prompt("go")))
        await async_wait_until(lambda: proc.stdin.write.called, describe=lambda: "the prompt")
        rid = json.loads(proc.stdin.write.call_args.args[0])["id"]
        for raw in frames[:answered]:
            _feed(reader, raw)
        _feed(reader, {**frames[answered], "id": rid})
        own = await await_until(prompt, what="the prompt's own turn")
        assert own[-1].kind == EVENT_COMPLETE and own[-1].stop_reason == stop_reason
        for raw in frames[answered + 1 :]:
            _feed(reader, raw)
        for _wake in wakes:
            await await_until(turn, what="the chat's call for the turn KAS started")
            turn.clear()
            assert handle.agent_turn_pending()
            store.take_wake(_SID)
            events = await await_until(
                asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="that turn"
            )
            assert events[-1].kind == EVENT_COMPLETE and events[-1].stop_reason == "end_turn"
            text = "".join(e.text for e in events if e.kind == EVENT_TEXT_CHUNK)
            origin = store.wake_origin(_SID)
            read.append((text, origin["reason"], origin["task_id"]))
        assert not handle.agent_turn_pending()
    finally:
        await _stop(loop)
    assert read == wakes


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
        self.pending = list(pending)

    def pump(self, _deadline: float) -> dict[str, Any] | None:
        if not self.pending:
            return None
        msg = self.pending.pop(0)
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


class _Recorded(_Lines):
    """An engine that sends a recording's lines, noting what the recorder sent and when."""

    def __init__(self, frames: list[dict[str, Any]]) -> None:
        super().__init__([], frames)
        self.sent: list[tuple[str, int]] = []
        #: The id the recording answers its prompt under: it depends on the parts recorded.
        self.prompt_id = next(f["id"] for f in frames if "stopReason" in (f.get("result") or {}))

    def send(self, method: str, _params: dict[str, Any]) -> int:
        self.notify(method, _params)
        return self.prompt_id

    def notify(self, method: str, _params: dict[str, Any]) -> None:
        self.sent.append((method, len(self.frames)))


@pytest.mark.parametrize(
    "part,name,last",
    [
        ("c", _CANCELLED_TURN, "wake end"),
        ("d", _CHECK_IN, "wake end"),
        ("e", _READ_IN_TURN, "the turn's answer"),
    ],
)
def test_a_part_reads_its_recording_to_the_last_line_and_fails_on_a_shorter_one(part, name, last):
    cap = _capture_script()
    fixture, drive_part, _seconds = cap.PARTS[part]
    assert fixture == name
    frames = _frames(name)
    whole = _Recorded(frames)
    drive_part(whole, _SID, float("inf"))
    assert whole.frames == frames
    short = _Recorded(frames)
    short.pending = frames[:-1]
    with pytest.raises(TimeoutError, match=last):
        drive_part(short, _SID, float("inf"))


def test_the_capture_cancels_the_turn_while_the_jobs_notice_waits_for_it():
    cap = _capture_script()
    engine = _Recorded(_frames(_CANCELLED_TURN))
    cap._drive_cancelled_turn(engine, _SID, float("inf"))
    assert [method for method, _at in engine.sent] == ["session/prompt", "session/cancel"]
    # Sent right after the row of the notice KAS holds, before any later line.
    assert cap._notice(engine.frames[engine.sent[1][1] - 1])["bufferOnly"] is True


def test_the_reducer_keeps_what_became_of_a_held_notice():
    """A recording reduced again is the recording, and a notice's read or clear stays."""
    cap = _capture_script()
    for name in _FIXTURES:
        assert cap.reduce_frames(_frames(name)) == _frames(name)
    kept = [_info("steering_injected"), _info("steering_cleared")]
    assert cap.reduce_frames([_info("context_usage"), *kept]) == kept


def test_the_capture_allows_only_the_commands_its_prompts_name():
    """Each recorded permission request was for the prompt's own command and is
    allowed once; the same request for any other command is rejected."""
    cap = _capture_script()
    asks = [
        f["params"]
        for name in _FIXTURES
        for f in _frames(name)
        if f.get("method") == "session/request_permission"
    ]
    assert len(asks) == len(_FIXTURES)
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
