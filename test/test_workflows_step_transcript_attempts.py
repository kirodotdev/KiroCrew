"""A step's transcript keeps each attempt's reply as its own entry.

A ``schema=`` step is re-asked when its reply is not schema-valid JSON, and every
attempt streams into the same ``StepTranscript`` (``step_on_event`` closes the earlier
attempt). The re-ask's reply must not be glued onto the end of the rejected reply:
the run page renders each text entry as its own block, so a glued entry reads as one
reply the model never gave.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_workflows_step_transcripts import _Provider, _Sessions

import kiro_crew.workflows.agent_exec as agent_exec
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK, AcpEvent
from kiro_crew.workflows import step_transcripts
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.step_transcripts import StepTranscript

pytestmark = pytest.mark.asyncio

_SCHEMA_STEP = (
    'META = {"name": "t"}\n'
    "async def workflow(ctx):\n"
    '    return await ctx.agent("count", schema={"type": "object", '
    '"properties": {"n": {"type": "integer"}}, "required": ["n"]})\n'
)

_REJECTED = "I counted three files."
_VALID = '{"n": 3}'


async def test_a_schema_re_ask_keeps_its_reply_apart_from_the_rejected_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter([_REJECTED, _VALID])

    async def _turn(_provider: Any, _msg: str, *, on_event: Any = None, **_k: Any) -> str:
        text = next(replies)
        await on_event(AcpEvent(kind=EVENT_TEXT_CHUNK, text=text))
        await on_event(AcpEvent(kind=EVENT_COMPLETE))
        return text

    monkeypatch.setattr(agent_exec, "stream_and_collect", _turn)
    fn = agent_exec.build_agent_fn(_Sessions(), run_id="wf_s")
    run = await WorkflowRunner(agent_fn=fn, audit=lambda *a, **k: None).run(
        _SCHEMA_STEP, run_id="wf_s", now="2026-12-07T00:00:00Z"
    )

    assert run.ok and run.result == {"n": 3}
    kept = step_transcripts.get("wf_s", "a0")
    assert kept is not None
    texts = [e["text"] for e in kept.snapshot()["entries"] if e["kind"] == "text"]
    assert texts == [_REJECTED, _VALID], f"two attempts read back as {texts!r}"


@pytest.mark.parametrize("kind", [EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK])
@pytest.mark.parametrize("attempts", [2, 3])
async def test_each_attempt_opens_its_own_entry(attempts: int, kind: str) -> None:
    transcript = StepTranscript("wf_n", "a0", str)
    for n in range(attempts):
        opts: dict[str, Any] = {"_on_progress": lambda *_a, **_k: None, "_transcript": transcript}
        # Each attempt's on_event closes the attempt before it, as a re-ask does; the
        # attempt ends without a turn-end frame, so its redactor's tail is flushed then.
        on_event = agent_exec.step_on_event(f"wf:wf_n:{n}", [], opts, _Provider())
        await on_event(AcpEvent(kind=kind, text=f"attempt {n} says hello"))
    transcript.settle()

    texts = [e["text"] for e in transcript.snapshot()["entries"]]
    assert len(texts) == attempts, f"{attempts} attempts read back as {texts!r}"
    assert texts == [f"attempt {n} says hello" for n in range(attempts)]
