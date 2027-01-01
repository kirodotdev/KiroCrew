"""A workflow step's transcript, kept in memory for the run page's read-only view.

The runner gives each live ``ctx.agent()`` call a ``StepTranscript``; every executor
path fills it through ``agent_exec.step_on_event`` (reply text and reasoning redacted
as a stream, each tool call with its status); the table keeps the newest steps within
their bounds and says which steps it let go; the read is the dashboard's alone.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.workflows.agent_exec as agent_exec
import kiro_crew.workflows.agent_pool as agent_pool
from kiro_crew import redaction_seams
from kiro_crew.acp.client import _TOOL_INTERRUPTED_MARKER
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    AcpEvent,
)
from kiro_crew.context_management import STREAMING_TEXT_MAX_CHARS
from kiro_crew.dashboard.handlers import workflows as handlers
from kiro_crew.security import redaction_switch
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.workflows import step_transcripts
from kiro_crew.workflows.registry import RunHandle, RunRegistry
from kiro_crew.workflows.runner import PROGRESS_MAX_TOOL_CHARS, WorkflowRunner, _redact_then_cut
from kiro_crew.workflows.step_transcripts import StepTranscript

pytestmark = pytest.mark.asyncio

#: A GitHub token with a valid checksum, streamed in two reasoning chunks.
_TOKEN = github_classic(seed=42127)

_ONE_STEP = 'META = {"name": "t"}\nasync def workflow(ctx):\n    return await ctx.agent("do it")\n'


class _Provider:
    async def new_conversation(self) -> None:
        return None

    def is_process_alive(self) -> bool:
        return True

    def set_delete_delay(self, seconds: float) -> None:
        return None


class _Sessions:
    async def get_or_create(self, key: str, **_kw: Any) -> tuple[_Provider, bool, bool]:
        return _Provider(), False, False

    def release(self, key: str, *, cleanup: bool = False) -> None:
        return None

    async def reset(self, key: str, *, ends_conversation: bool = False) -> None:
        return None

    async def end_children_for(self, key: str) -> None:
        return None

    async def run_identity_check(self) -> None:
        return None

    def is_retiring(self, key: str) -> bool:
        return False

    async def recycle_if_sandbox_tightened(self, key: str) -> bool:
        return False

    async def destroy(self, key: str) -> None:
        return None


async def _turn(_provider: Any, _msg: str, *, on_event: Any = None, **_k: Any) -> str:
    """Reasoning whose token is split around a tool call's frame, the call, then a reply."""
    for event in (
        AcpEvent(kind=EVENT_THINKING_CHUNK, text="I will read " + _TOKEN[:12]),
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="Read a.txt", tool_status="pending"
        ),
        AcpEvent(kind=EVENT_THINKING_CHUNK, text=_TOKEN[12:] + " first."),
        AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="tc-1", tool_status="completed"),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
        AcpEvent(kind=EVENT_COMPLETE),
    ):
        await on_event(event)
    return "Done."


@pytest.mark.parametrize("executor", ["cold", "pooled", "unpooled"])
async def test_every_executor_keeps_the_steps_transcript_redacted_as_it_streams(
    executor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = StepTranscript("wf_x", "a0", lambda title: title)
    opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
    if executor == "cold":
        monkeypatch.setattr(agent_exec, "stream_and_collect", _turn)
        fn = agent_exec.build_agent_fn(_Sessions(), run_id="wf_x")
        assert await fn("do it", opts) == "Done."
    else:
        monkeypatch.setattr(agent_pool, "stream_and_collect", _turn)
        fn, pool = agent_pool.build_pooled_agent_fn(_Sessions(), run_id="wf_x", max_workers=1)
        if executor == "unpooled":
            opts["session"] = "chain-A"
        try:
            assert await fn("do it", opts) == "Done."
        finally:
            await pool.shutdown()

    entries = transcript.snapshot()["entries"]
    assert [e["kind"] for e in entries] == ["thinking", "tool", "thinking", "text"]
    assert entries[1] == {"kind": "tool", "text": "Read a.txt", "status": "completed"}
    assert entries[3]["text"] == "Done." and entries[2]["text"].endswith(" first.")
    kept = "".join(e["text"] for e in entries)
    # The tool frame between the two chunks released the reasoning, never flushed it,
    # so neither half of the token is kept on its own.
    assert _TOKEN[:12] not in kept and _TOKEN[12:] not in kept
    assert step_transcripts.get("wf_x", "a0") is transcript


async def test_the_runner_keeps_a_live_calls_transcript_and_none_for_a_replayed_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_exec, "stream_and_collect", _turn)
    fn = agent_exec.build_agent_fn(_Sessions(), run_id="wf_r")
    runner = WorkflowRunner(agent_fn=fn, audit=lambda *a, **k: None)

    fingerprints: dict[int, str] = {}

    def checkpoint(index: int, *, fingerprint: str = "", **_k: Any) -> None:
        fingerprints[index] = fingerprint

    live = await runner.run(
        _ONE_STEP, run_id="wf_r", now="2026-11-29T00:00:00Z", on_agent_result=checkpoint
    )
    kept = step_transcripts.get("wf_r", "a0")
    assert live.ok and kept is not None
    assert kept._settled  # the runner's ``finally`` settled the call
    assert kept.snapshot()["entries"][-1] == {"kind": "text", "text": "Done."}

    replayed = await runner.run(
        _ONE_STEP,
        run_id="wf_p",
        now="2026-11-29T00:00:00Z",
        replay_results=live.agent_results,
        replay_before=1,
        replay_fingerprints=fingerprints,
    )
    assert replayed.ok and replayed.result == "Done."
    assert step_transcripts.get("wf_p", "a0") is None


async def test_the_table_and_each_transcript_stay_within_their_bounds() -> None:
    assert step_transcripts.MAX_CHARS == STREAMING_TEXT_MAX_CHARS
    for n in range(step_transcripts.MAX_STEPS + 1):
        StepTranscript("wf_b", f"a{n}", str).add_text("text", "x")
    let_go = step_transcripts.get("wf_b", "a0")
    assert let_go is not None and let_go.snapshot() == {"entries": [], "dropped": True}
    assert step_transcripts.get("wf_b", f"a{step_transcripts.MAX_STEPS}") is not None

    long = StepTranscript("wf_l", "a0", str)
    long.tool("tc-1", "Read a.txt", "completed", start=True)
    long.add_text("text", "y" * step_transcripts.MAX_CHARS)
    snapshot = long.snapshot()
    assert snapshot["dropped"] is True
    assert snapshot["entries"] == [{"kind": "text", "text": "y" * (step_transcripts.MAX_CHARS - 1)}]


async def test_the_table_lets_a_settled_transcript_go_before_a_running_one() -> None:
    running = StepTranscript("wf_e", "a0", str)
    running.add_text("text", "still going")
    running.close()  # an earlier attempt ending, as ``step_on_event`` closes it: still running
    for n in range(1, step_transcripts.MAX_STEPS + 1):
        settled = StepTranscript("wf_e", f"a{n}", str)
        settled.add_text("text", "done")
        settled.settle()

    assert len(step_transcripts._table) == step_transcripts.MAX_STEPS
    assert step_transcripts.get("wf_e", "a0") is running
    oldest_settled = step_transcripts.get("wf_e", "a1")
    assert oldest_settled is not None
    assert oldest_settled.snapshot() == {"entries": [], "dropped": True}
    next_settled = step_transcripts.get("wf_e", "a2")
    assert next_settled is not None
    assert next_settled.snapshot()["entries"] == [{"kind": "text", "text": "done"}]


async def test_the_table_says_which_steps_it_let_go_within_the_same_bound() -> None:
    dropped = {"entries": [], "dropped": True}
    StepTranscript("wf_h", "a0", str).add_text("text", "x")
    for n in range(step_transcripts.MAX_STEPS + 1):
        StepTranscript("wf_g", f"a{n}", str).add_text("text", "x")
    let_go = [step_transcripts.get(run_id, "a0") for run_id in ("wf_h", "wf_g")]
    assert [kept.snapshot() if kept else None for kept in let_go] == [dropped, dropped]
    assert step_transcripts.get("wf_g", "a-never") is None

    # The keys of the ones let go are bounded like the table: the oldest goes first.
    for n in range(2 * step_transcripts.MAX_STEPS):
        StepTranscript("wf_k", f"a{n}", str).add_text("text", "x")
    assert len(step_transcripts._let_go) == step_transcripts.MAX_STEPS
    assert step_transcripts.get("wf_h", "a0") is None


async def test_the_transcript_is_redacted_in_full_inside_a_chat_seam_with_redaction_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run started from the owner's chat turn streams inside its seam; a teammate reads this."""
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    transcript = StepTranscript(
        "wf_s", "a0", lambda title: _redact_then_cut(title, PROGRESS_MAX_TOOL_CHARS)
    )
    opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
    with redaction_seams.output_seam(redaction_seams.CHAT):
        assert redaction_switch.credential_pass_bypassed() is True
        on_event = agent_exec.step_on_event("wf:wf_s:0", [], opts, _Provider())
        for event in (
            AcpEvent(kind=EVENT_THINKING_CHUNK, text="checking " + _TOKEN[:12]),
            AcpEvent(kind=EVENT_THINKING_CHUNK, text=_TOKEN[12:] + " now"),
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="Read " + _TOKEN),
            AcpEvent(kind=EVENT_COMPLETE),
        ):
            await on_event(event)

    kept = "".join(e["text"] for e in transcript.snapshot()["entries"])
    assert kept.startswith("checking ")
    assert _TOKEN[:12] not in kept and _TOKEN[12:] not in kept


async def test_a_tool_calls_id_and_status_are_bounded_and_each_call_counts() -> None:
    huge = StepTranscript("wf_t", "a0", lambda t: t[:PROGRESS_MAX_TOOL_CHARS])
    call_id, status = "i" * 1_000_000, "s" * 1_000_000
    huge.tool(call_id, "Read a.txt", status, start=True)
    huge.tool(call_id, status=status)
    assert [len(key) for key in huge._tools] == [32]
    assert huge.snapshot()["entries"] == [
        {"kind": "tool", "text": "Read a.txt", "status": "s" * PROGRESS_MAX_TOOL_CHARS}
    ]

    many = StepTranscript("wf_t", "a1", str)
    for n in range(step_transcripts.MAX_CHARS + 10):
        many.tool(f"tc-{n}", start=True)
    snapshot = many.snapshot()
    assert snapshot["dropped"] is True
    assert len(snapshot["entries"]) <= step_transcripts.MAX_CHARS
    assert len(many._tools) <= step_transcripts.MAX_CHARS


async def test_a_step_that_fails_mid_turn_keeps_what_its_redactor_still_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fails(_provider: Any, _msg: str, *, on_event: Any = None, **_k: Any) -> str:
        await on_event(AcpEvent(kind=EVENT_THINKING_CHUNK, text="Diagnosing"))
        raise RuntimeError("the backend went away")

    monkeypatch.setattr(agent_exec, "stream_and_collect", _fails)
    fn = agent_exec.build_agent_fn(_Sessions(), run_id="wf_f")
    run = await WorkflowRunner(agent_fn=fn, audit=lambda *a, **k: None).run(
        _ONE_STEP, run_id="wf_f", now="2026-11-29T00:00:00Z"
    )

    assert list(run.agent_errors.values()) == ["RuntimeError: the backend went away"]
    kept = step_transcripts.get("wf_f", "a0")
    assert kept is not None
    assert kept.snapshot()["entries"] == [{"kind": "thinking", "text": "Diagnosing"}]


async def test_a_reply_after_a_tool_call_stays_after_the_call() -> None:
    transcript = StepTranscript("wf_o", "a0", str)
    opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
    on_event = agent_exec.step_on_event("wf:wf_o:0", [], opts, _Provider())
    for event in (
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="I will read the file. "),
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="Read a.txt"),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done"),
        AcpEvent(kind=EVENT_COMPLETE),
    ):
        await on_event(event)

    entries = transcript.snapshot()["entries"]
    assert [e["kind"] for e in entries] == ["text", "tool", "text"]
    assert entries[-1]["text"] == "Done"


async def test_a_steering_note_that_was_cut_takes_in_no_later_text() -> None:
    fallback = AcpEvent(kind=EVENT_MODEL_FALLBACK)
    report = AcpEvent(kind=EVENT_TEXT_CHUNK, text=_TOOL_INTERRUPTED_MARKER)
    answer = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Ready.")
    for then in ([report], [fallback, answer], [AcpEvent(kind=EVENT_COMPLETE), answer]):
        transcript = StepTranscript("wf_n", "a0", str)
        opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
        on_event = agent_exec.step_on_event("wf:wf_n:0", [], opts, _Provider())
        cut = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Looking. [STEERING steer-1: I left")
        for event in (cut, *then, AcpEvent(kind=EVENT_COMPLETE)):
            await on_event(event)

        entries = [e["text"] for e in transcript.snapshot()["entries"]]
        assert entries == ["Looking. [STEERING steer-1: I left", then[-1].text]


async def test_a_sentences_last_word_stays_before_the_tool_call_that_follows_it() -> None:
    transcript = StepTranscript("wf_w", "a0", str)
    opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
    on_event = agent_exec.step_on_event("wf:wf_w:0", [], opts, _Provider())
    for event in (
        AcpEvent(kind=EVENT_THINKING_CHUNK, text="I will read the file."),
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="Read a.txt"),
        AcpEvent(kind=EVENT_THINKING_CHUNK, text="Done."),
        AcpEvent(kind=EVENT_COMPLETE),
    ):
        await on_event(event)

    entries = transcript.snapshot()["entries"]
    assert [(e["kind"], e["text"]) for e in entries] == [
        ("thinking", "I will read the file."),
        ("tool", "Read a.txt"),
        ("thinking", "Done."),
    ]


def _client(caller: dict[str, Any]) -> TestClient:
    registry = RunRegistry()
    registry.register(RunHandle(run_id="wf_1", name="t", task=None), persist=False)

    @web.middleware
    async def as_caller(request: web.Request, handler: Any) -> web.StreamResponse:
        for key, value in caller.items():
            request[key] = value
        return await handler(request)

    app = web.Application(middlewares=[as_caller])
    app["state"] = SimpleNamespace(
        workflow_service=SimpleNamespace(registry=registry), owner_id="owner"
    )
    app.router.add_get(
        "/api/workflows/runs/{run_id}/agents/{agent_id}/transcript",
        handlers.api_workflow_step_transcript,
    )
    return TestClient(TestServer(app))


@pytest.mark.parametrize(
    ("caller", "path", "status"),
    [
        ({"app": "", "user": "owner"}, "wf_1/agents/a0", 200),
        ({"app": "", "user": "owner"}, "wf_1/agents/a1", 404),
        ({"app": "", "user": "owner"}, "wf_gone/agents/a0", 404),
        ({"app": "some-app", "user": "owner"}, "wf_1/agents/a0", 403),
        ({"internal_auth": True, "user": "owner"}, "wf_1/agents/a0", 403),
    ],
)
async def test_only_the_dashboard_reads_a_kept_transcript_of_a_run_it_holds(
    caller: dict[str, Any], path: str, status: int
) -> None:
    StepTranscript("wf_1", "a0", str).add_text("thinking", "checking " + _TOKEN)
    StepTranscript("wf_gone", "a0", str).add_text("text", "kept")
    async with _client(caller) as client:
        response = await client.get(f"/api/workflows/runs/{path}/transcript")
        assert response.status == status
        if status == 200:
            body = await response.json()
            assert body["dropped"] is False and body["entries"][0]["kind"] == "thinking"
            assert _TOKEN not in body["entries"][0]["text"]
