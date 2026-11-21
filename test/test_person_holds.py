"""``person_holds``: the requests only a person may answer, judged from the request alone."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import person_holds, web_ask_rule
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent


def _plan() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="Approve the workflow plan",
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )


def test_a_plan_handoff_is_held_in_every_build():
    event = _plan()
    assert person_holds.held_phrases(event) == ["this request hands a Kiro Workflows run its plan"]
    assert person_holds.hold_code(event) == person_holds.PLAN_HANDOFF_CODE
    assert person_holds.unattended_refusal(event) == (
        "this request hands a Kiro Workflows run its plan, so a person must approve it, "
        "and this surface has no approver"
    )


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(AcpEvent(kind=EVENT_PERMISSION_REQUEST, title="fs_write"), id="plain"),
        pytest.param(
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="Run",
                harness_tool_id="execute_bash",
                kas_builtin_ids=True,
            ),
            id="other-kas-tool",
        ),
        pytest.param(
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="Run the workflow",
                harness_tool_id="run_workflow",
                kas_builtin_ids=True,
            ),
            id="run-workflow",
        ),
    ],
)
def test_any_other_request_is_not_held(event):
    assert person_holds.held_phrases(event) == []
    assert person_holds.hold_code(event) == ""
    assert person_holds.unattended_refusal(event) == ""


def test_an_organisations_web_ask_keeps_its_own_phrase_and_code(monkeypatch):
    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: True))
    event = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Fetching https://example.com",
        harness_tool_id="web_fetch",
        kas_builtin_ids=True,
        kas_managed_ask=True,
    )
    assert person_holds.held_phrases(event) == web_ask_rule.held_phrases(event) != []
    assert person_holds.hold_code(event) == "web_ask_rule"
    assert person_holds.unattended_refusal(event) == web_ask_rule.unattended_refusal(event)
