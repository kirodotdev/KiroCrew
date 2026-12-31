"""A sub-agent stopped at its turn or child-escalation limit hands its parent what it wrote.

``docs/architecture/resource-protection.md`` says the turn limit "stops execution, returns
partial output". The run keeps the text it streamed before the limit as ``info.result``,
but the parent's completion event (``_compose_subagent_completion``) only quotes a failed
run's output when the record flags it partial, and the limit bails never set that flag.
So the parent reads ``Error: turn_limit:N`` alone and the work its child reported is
lost to it. Each test drives a real ``SubagentManager`` run through ``_run_inner`` against
the in-process fake backend of ``test_subagent_limit_bail_usage``, then composes the
parent's completion from the run's own record and counts what reached it.
"""

from __future__ import annotations

import pytest
from test_subagent_limit_bail_usage import (  # noqa: F401  (autouse fixtures)
    _TERMINAL_CREDITS,
    _close_subagent_managers,
    _pinned_data_home,
    _request,
    _Run,
    _terminal,
    _text,
)

from kiro_crew.slack.gateway import _compose_subagent_completion
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_FINDING = "ROOT-CAUSE: parser.py:40 drops the last token. "


def _limit_run(kind: str, text: str) -> tuple[_Run, str]:
    if kind == "turn_limit":
        before = [_text(text), _request(1), _request(2)]
        return _Run(before, [_terminal("cancelled", _TERMINAL_CREDITS)]), "turn_limit:1"
    # One turn of the run's own, then child escalations past max(turn_limit * 3, 60).
    children = [_request(100 + index, child=True) for index in range(61)]
    before = [_text(text), _request(1), *children]
    return (
        _Run(before, [_terminal("cancelled", _TERMINAL_CREDITS)]),
        "child_escalation_limit:60",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["turn_limit", "child_escalation_limit"])
async def test_the_parent_is_handed_what_the_run_wrote_before_its_limit(kind: str):
    run, error = _limit_run(kind, _FINDING)
    await run.run()
    assert run.info.error == error

    report = _compose_subagent_completion(run.info, _flush_only=False)
    assert report.status == "failed"
    # The limit is still named, and the work done before it reaches the parent once.
    assert report.detail.count(error) == 1, report.detail
    assert (
        report.announce.count(_FINDING.strip()) == 1
    ), f"the parent's completion dropped the run's output: {report.announce!r}"
    assert "did NOT finish" in report.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["turn_limit", "child_escalation_limit"])
async def test_a_limit_report_sets_the_runs_parts_apart(kind: str):
    run, error = _limit_run(kind, "It runs.")
    run.backend.before.insert(2, _text("It ended."))
    await run.run()

    assert run.info.error == error
    assert run.info.result == "It runs.\n\nIt ended."


@pytest.mark.asyncio
async def test_a_long_partial_is_held_to_the_completion_keep():
    """The output a limit kept goes to the parent under the same completion keep as every
    other ending, not whole: 20 lines of the child's work against a 300-char keep."""
    lines = [f"line {i:02d} of the child's work before its limit.\n" for i in range(20)]
    keep = 300
    run, _ = _limit_run("turn_limit", "".join(lines))
    run.manager._completion_keep = "head"
    run.manager._completion_keep_chars = keep
    await run.run()

    report = _compose_subagent_completion(run.info, _flush_only=False)
    lines_in_announce = sum(1 for line in lines if line.strip() in report.announce)
    # The first lines fit inside the keep; the rest stay in result.txt.
    assert 1 <= lines_in_announce <= keep // len(lines[0]) + 1, report.announce
    assert run.info.result_truncated is True


@pytest.mark.asyncio
async def test_a_limit_stop_with_no_text_reads_as_before():
    run = _Run([_request(1), _request(2)], [_terminal("cancelled", _TERMINAL_CREDITS)])
    await run.run()
    assert run.info.error == "turn_limit:1"
    assert run.info.partial is False
    assert run.info.result == "_Partial output._"
    assert _compose_subagent_completion(run.info, _flush_only=False).status == "failed"


@pytest.mark.asyncio
async def test_the_partial_loses_the_protocol_frames_every_other_ending_strips():
    ack = "[STEERING steer-1a2b3c4d-0e5f: Posted both comments on the PR.]"
    text = f"{ack}\n{_FINDING}\n[OPTIONS: Fix it | Leave it]"
    run, _ = _limit_run("turn_limit", text)
    await run.run()

    report = _compose_subagent_completion(run.info, _flush_only=False)
    assert report.announce.count(_FINDING.strip()) == 1, report.announce
    assert "steer-1a2b3c4d" not in report.announce
    assert "[OPTIONS:" not in report.announce


@pytest.mark.asyncio
async def test_the_partial_is_redacted_whole_before_the_keep_cuts_it():
    """A tail keep that cuts off a secret's label must not hand the parent the secret:
    the label sits in the cut-off head, so only whole-text redaction still sees it."""
    head = f"aws_secret_access_key={SAMPLE_AWS_SECRET}\n"
    keep = len(head) + 200 - len("aws_secret_access_key=")
    run, _ = _limit_run("turn_limit", head + "y" * 200)
    run.manager._completion_keep = "tail"
    run.manager._completion_keep_chars = keep
    await run.run()

    report = _compose_subagent_completion(run.info, _flush_only=False)
    assert run.info.result_truncated is True
    assert SAMPLE_AWS_SECRET not in report.announce, report.announce
    assert SAMPLE_AWS_SECRET not in run.info.result
