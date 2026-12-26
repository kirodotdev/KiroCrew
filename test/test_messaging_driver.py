"""Tests for the channel-neutral TurnDriver (v1b-2).

Drives the TurnDriver with a scripted provider into a recording renderer and
asserts the provider event stream is translated into the correct abstract
output-event sequence, redaction is applied, and the approval ladder calls
approve_tool/reject_tool correctly.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from redaction_structured_cases import aws_secret, github_classic

from kiro_crew import session_directive
from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
    TurnUsage,
)
from kiro_crew.constants import (
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    STEER_NOTICE_BOUND_SECS,
    split_trailing_protocol_suffix,
)
from kiro_crew.messaging import (
    APPROVAL_AUTO,
    APPROVAL_INTERACTIVE,
    TransportCapabilities,
    TurnDriver,
    driver,
)
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.monitoring.completion import MonitorCompletionHook
from kiro_crew.monitoring.models import MonitorActionCompletion, MonitorActionDisposition
from kiro_crew.testing.wait import await_until, finished

SECRET = github_classic(seed=142)


class _RecordingRenderer(Renderer):
    def __init__(self):
        super().__init__(TransportCapabilities())
        self.events: list[tuple] = []

    async def on_text_chunk(self, text):
        self.events.append(("text_chunk", text))

    async def on_thinking(self, text):
        self.events.append(("thinking", text))

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        self.events.append(("tool_call", tool_call_id, title))

    async def on_tool_result(self, tool_call_id, tool_status):
        self.events.append(("tool_result", tool_call_id, tool_status))

    async def on_prompt_choice(
        self, options, request_id, tool_title="", tool_purpose="", tool_input=""
    ):
        self.events.append(("prompt_choice", options, request_id, tool_title, tool_purpose))

    async def on_compaction(self, pct):
        self.events.append(("compaction", pct))

    async def on_done(self, stop_reason=""):
        self.events.append(("done", stop_reason))

    async def on_steer_consumed(self, summary=""):
        self.events.append(("steer_consumed", summary))


class _ScriptedProvider:
    def __init__(self, events):
        self._events = events
        self.approved: list = []
        self.rejected: list = []

    async def stream(self, message):
        for ev in self._events:
            yield ev

    async def approve_tool(self, request_id, *, always=False):
        self.approved.append(request_id)

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


def _run(provider, renderer, **kw):
    driver = TurnDriver(provider, renderer, **kw)
    return asyncio.run(driver.run("hello"))


class TestTurnDriverTranslation:
    def test_text_and_complete(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Hello "),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="world"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        assert out == "Hello world"
        assert [e[0] for e in r.events] == ["text_chunk", "text_chunk", "done"]

    def test_safe_complete_reports_monitor_action_once(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason="max_tokens",
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                )
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        hook = MonitorCompletionHook("monitor1", "failure-a", _capture)
        _run(p, r, monitor_completion=hook)

        assert len(completions) == 1
        assert completions[0].disposition is MonitorActionDisposition.FAILURE
        assert completions[0].input_tokens == 20
        assert completions[0].output_tokens == 5

    @pytest.mark.parametrize(
        "stop_reason",
        [
            "",
            "timeout",
            "stale_recover",
            "error: cancel unacked",
            "error: tool stall",
            "error: compaction failed",
        ],
    )
    def test_synthetic_complete_does_not_report_monitor_action(self, stop_reason):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason=stop_reason,
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                )
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        hook = MonitorCompletionHook("monitor1", "failure-a", _capture)
        _run(p, r, monitor_completion=hook)

        assert completions == []

    def test_real_end_turn_reports_monitor_success(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason="end_turn",
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                )
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        _run(p, r, monitor_completion=MonitorCompletionHook("monitor1", "failure-a", _capture))

        assert len(completions) == 1
        assert completions[0].disposition is MonitorActionDisposition.SUCCESS

    def test_synthesized_end_turn_does_not_report_monitor_action(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason="end_turn",
                    synthetic_completion=True,
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                )
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        _run(p, r, monitor_completion=MonitorCompletionHook("monitor1", "failure-a", _capture))

        assert completions == []

    def test_monitor_authorization_is_rechecked_before_provider_stream(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider([AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
        completions: list[MonitorActionCompletion] = []
        authorizations: list[tuple[str, str]] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        async def _authorize(monitor_id: str, fingerprint: str) -> bool:
            authorizations.append((monitor_id, fingerprint))
            return False

        hook = MonitorCompletionHook(
            "monitor1",
            "failure-a",
            _capture,
            authorization_callback=_authorize,
        )
        out = _run(p, r, monitor_completion=hook)

        assert out == ""
        assert authorizations == [("monitor1", "failure-a")]
        assert not hook.accepted
        assert completions == []
        assert r.events == []

    def test_monitor_closing_gate_runs_before_acceptance_and_provider_stream(self):
        r = _RecordingRenderer()
        order: list[str] = []

        class _OrderedProvider(_ScriptedProvider):
            async def stream(self, message):
                order.append("stream")
                for event in self._events:
                    yield event

        p = _OrderedProvider([AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])

        async def _capture(_completion: MonitorActionCompletion) -> None:
            return None

        async def _authorize(_monitor_id: str, _fingerprint: str) -> bool:
            order.append("authorize")
            return True

        hook = MonitorCompletionHook(
            "monitor1",
            "failure-a",
            _capture,
            authorization_callback=_authorize,
        )

        def _guard() -> None:
            order.append("guard")
            assert not hook.accepted

        _run(p, r, monitor_completion=hook, closing_gate=_guard)

        assert order == ["authorize", "guard", "stream"]
        assert hook.accepted

    def test_monitor_closing_gate_refusal_never_accepts_or_streams(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider([AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])

        async def _capture(_completion: MonitorActionCompletion) -> None:
            return None

        hook = MonitorCompletionHook("monitor1", "failure-a", _capture)

        def _guard() -> None:
            raise RuntimeError("gateway closing")

        with pytest.raises(RuntimeError, match="gateway closing"):
            _run(p, r, monitor_completion=hook, closing_gate=_guard)

        assert not hook.accepted
        assert r.events == []

    def test_safe_complete_reports_monitor_action_before_renderer_finalization(self):
        class _CancellingDoneRenderer(_RecordingRenderer):
            async def on_done(self, stop_reason=""):
                await super().on_done(stop_reason)
                raise asyncio.CancelledError

        r = _CancellingDoneRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason="max_tokens",
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                )
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        hook = MonitorCompletionHook("monitor1", "failure-a", _capture)
        with pytest.raises(asyncio.CancelledError):
            _run(p, r, monitor_completion=hook)

        assert len(completions) == 1
        assert completions[0].input_tokens == 20
        assert completions[0].output_tokens == 5

    def test_safe_complete_reports_monitor_action_before_buffered_rendering(self):
        class _FailingTextRenderer(_RecordingRenderer):
            async def on_text_chunk(self, text):
                raise RuntimeError("transport unavailable")

        r = _FailingTextRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="✅ Conversation comp"),
                AcpEvent(
                    kind=EVENT_COMPLETE,
                    stop_reason="max_tokens",
                    usage=TurnUsage(input_tokens=20, output_tokens=5),
                ),
            ]
        )
        completions: list[MonitorActionCompletion] = []

        async def _capture(completion: MonitorActionCompletion) -> None:
            completions.append(completion)

        hook = MonitorCompletionHook("monitor1", "failure-a", _capture)
        with pytest.raises(RuntimeError, match="transport unavailable"):
            _run(p, r, monitor_completion=hook)

        assert len(completions) == 1
        assert completions[0].input_tokens == 20
        assert completions[0].output_tokens == 5

    def test_tool_calls_emit_uniform_tool_call(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="grep", tool_final=False),
                AcpEvent(
                    kind=EVENT_TOOL_CALL, tool_call_id="t1", tool_output="ok", tool_final=True
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        _run(p, r)
        kinds = [e[0] for e in r.events]
        # Every EVENT_TOOL_CALL maps to one uniform tool_call (no start/result split).
        assert kinds == ["tool_call", "tool_call", "done"]

    def test_terminal_tool_result_emits_tool_result_event(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="grep", tool_final=False),
                # A non-terminal update is NOT an outcome and must not be forwarded.
                AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_status="in_progress"),
                AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_status="failed"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        _run(p, r)
        assert ("tool_result", "t1", "failed") in r.events
        assert not any(e[0] == "tool_result" and e[2] == "in_progress" for e in r.events)

    def test_tool_result_without_call_id_is_not_forwarded(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="", tool_status="failed"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        _run(p, r)
        assert not any(e[0] == "tool_result" for e in r.events)

    def test_compaction(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_COMPACTION_STATUS, context_usage_pct=82.0),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        _run(p, r)
        assert ("compaction", 82.0) in r.events

    def test_steering_marker_is_structured_not_delivered(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_TEXT_CHUNK,
                    text="before [STEERING steer-7e6a4a0d94314d2db: obey latest] after",
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        emitted = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert "STEERING" not in out and "steer-" not in emitted
        assert "obey latest" not in emitted
        assert out == emitted
        assert ("steer_consumed", "obey latest") in r.events

    def test_steering_summary_is_redacted_before_structured_event(self):
        r = _RecordingRenderer()
        secret = SECRET
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_TEXT_CHUNK,
                    text=f"before [STEERING steer-7e6a4a0d94314d2db: use {secret}] after",
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        _run(p, r)
        summaries = [e[1] for e in r.events if e[0] == "steer_consumed"]
        assert len(summaries) == 1
        assert secret not in summaries[0]
        assert "[REDACTED" in summaries[0]

    def test_steering_marker_split_across_chunks_never_leaks(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="before [STEERING steer-7e6a4a0d"),
                AcpEvent(kind=EVENT_STEER_CONSUMED, text="obey latest"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="94314d2db: obey latest] after"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        emitted = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert "7e6a4a0d" not in emitted and "94314d2db" not in emitted
        assert "STEERING" not in emitted and "obey latest" not in emitted
        assert "before" in out and "after" in out
        assert [e[0] for e in r.events].count("steer_consumed") == 1

    def test_options_block_is_preserved_by_shared_filter(self):
        r = _RecordingRenderer()
        text = "Choose one.\n\n[OPTIONS: Continue | Stop]"
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=text),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        assert out == text
        assert "[OPTIONS: Continue | Stop]" in out

    @pytest.mark.parametrize("lead", ["\u2705 ", ""], ids=["saved-glyph", "plain"])
    def test_compaction_summary_body_becomes_terse_notice(self, lead):
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=lead + "Conversation comp"),
                AcpEvent(
                    kind=EVENT_TEXT_CHUNK,
                    text="acted: ## OBJECTIVE\ninternal operating instructions",
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        emitted = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert out == emitted == "Context compacted."
        assert "OBJECTIVE" not in emitted
        assert "operating instructions" not in emitted

    @pytest.mark.parametrize("terminal", [True, False], ids=["complete", "no-terminal"])
    def test_a_quoted_directive_marker_line_never_reaches_the_channel(self, terminal):
        """A reply that repeats a directive tool's result loses each marker line, one
        split across frames and one indented, and keeps every other byte: the sentinel
        inside a sentence, and a non-directive kind on the last line, which only the
        turn's flush can hand on, stay as written."""
        quoted = session_directive.encode("autonudge_stop", {"reason": "done"}, "Stop REQUESTED.")
        marker = quoted.split("\n")[-1]
        kept = (
            f'DONE {session_directive.SENTINEL} stays\n{session_directive.SENTINEL}{{"kind":"x"}}'
        )
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"Result:\n{quoted[:-9]}"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"{quoted[-9:]}\n  {marker}\n{kept}"),
                *([AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")] if terminal else []),
            ]
        )
        out = _run(p, r)
        emitted = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert out == emitted == f"Result:\nStop REQUESTED.\n{kept}"

    def test_a_tool_call_ends_the_line_the_marker_filter_holds(self):
        """A quoted marker the text before a tool call ends on is dropped at the call,
        never joined to the text after it, and that text stays ahead of the card."""
        quoted = session_directive.encode("autonudge_stop", {"reason": "done"}, "Stop REQUESTED.")
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"Result:\n{quoted}"),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="a"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Next."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert _run(p, r) == "Result:\nStop REQUESTED.\nNext."
        assert r.events[:2] == [
            ("text_chunk", "Result:\nStop REQUESTED.\n"),
            ("tool_call", "t1", "a"),
        ]

    def test_a_line_that_cannot_be_a_marker_streams_before_its_newline(self):
        """Only a line that could still become a marker waits for its newline: the
        start of any other line reaches the renderer before the next event does."""
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Hi there, "),
                AcpEvent(kind=EVENT_THINKING_CHUNK, text="t"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="done."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert _run(p, r) == "Hi there, done."
        assert r.events[:2] == [("text_chunk", "Hi there, "), ("thinking", "t")]


def _unfinished_turn(stop_reason: str, *, with_text: bool = True) -> list[AcpEvent]:
    events = [AcpEvent(kind=EVENT_TEXT_CHUNK, text="Here is the first half of the pl")]
    return [*(events if with_text else []), AcpEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason)]


class TestUnfinishedTurn:
    """The session handle ends a turn the backend never finished with
    stop_reason "timeout" (its turn ceiling) or "stale_recover". The partial
    text is kept, the timeout notice follows it as the turn's last text, and
    the driver marks the turn unfinished so the dispatcher books a failure and
    resets the session."""

    @pytest.mark.parametrize("stop_reason", ["timeout", "stale_recover"])
    def test_the_notice_follows_the_partial_text(self, stop_reason):
        renderer = _RecordingRenderer()
        driver = TurnDriver(_ScriptedProvider(_unfinished_turn(stop_reason)), renderer)

        text = asyncio.run(driver.run("hello"))

        shown = "".join(t for k, t in renderer.events if k == "text_chunk")
        assert shown.startswith(
            "Here is the first half of the pl\n\n⏱️ The agent did not finish"
        ), shown
        assert renderer.events[-1] == ("done", stop_reason)
        assert text == "Here is the first half of the pl"
        assert driver.empty_turn_notice == ""
        assert getattr(driver, "unfinished_turn", False) is True

    def test_a_textless_unfinished_turn_shows_the_notice_alone(self):
        renderer = _RecordingRenderer()
        driver = TurnDriver(
            _ScriptedProvider(_unfinished_turn("timeout", with_text=False)), renderer
        )

        asyncio.run(driver.run("hello"))

        shown = "".join(t for k, t in renderer.events if k == "text_chunk")
        assert shown.startswith("⏱️ The agent did not finish"), shown
        assert driver.empty_turn_notice == "", "the textless verdict is not owed on top"

    @pytest.mark.parametrize("stop_reason", ["end_turn", "cancelled"])
    def test_a_finished_or_cancelled_turn_gets_no_timeout_notice(self, stop_reason):
        renderer = _RecordingRenderer()
        driver = TurnDriver(_ScriptedProvider(_unfinished_turn(stop_reason)), renderer)

        assert asyncio.run(driver.run("hello")) == "Here is the first half of the pl"
        assert getattr(driver, "unfinished_turn", False) is False
        shown = "".join(t for k, t in renderer.events if k == "text_chunk")
        assert "did not finish" not in shown


class TestApprovalLadder:
    def _perm_script(self):
        return [
            AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", options=[{"id": "approve"}]),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

    def test_auto_approves(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script())
        _run(p, r, approval_mode=APPROVAL_AUTO)
        assert p.approved == ["rq1"]
        assert p.rejected == []
        # In auto mode, prompt_choice is NOT dispatched (no UI shown)
        assert ("prompt_choice", [{"id": "approve"}], "rq1") not in r.events

    def test_interactive_denies_by_default(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script())
        _run(p, r, approval_mode=APPROVAL_INTERACTIVE)
        assert p.rejected == ["rq1"]
        assert p.approved == []

    def test_interactive_decider_approves(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script())

        async def decider(event):
            return True

        _run(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=decider)
        assert p.approved == ["rq1"]

    @pytest.mark.parametrize(
        "rung",
        [
            {"approval_mode": APPROVAL_AUTO},
            {"approval_mode": APPROVAL_INTERACTIVE, "tool_gate": lambda ev: "auto_approve"},
            {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_tool": lambda ev: True},
            {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_session": lambda: True},
        ],
        ids=["auto", "gate-name-grant", "auto-approve-tool", "session-trust"],
    )
    @pytest.mark.parametrize("held", [True, False])
    def test_a_held_bot_limit_asks_the_decider_on_every_auto_rung(self, monkeypatch, held, rung):
        """A call under a moved Bot's held limit is never auto-approved (``mate_held_rules``)."""
        from kiro_crew import mate_held_rules
        from kiro_crew.messaging import driver as driver_mod

        monkeypatch.setattr(
            mate_held_rules, "held_for", lambda *a, **k: ["deny shell"] if held else []
        )
        monkeypatch.setattr(
            driver_mod.name_grant, "refusal_for_event", AsyncMock(return_value=None)
        )
        asked: list = []
        seen: list = []

        async def decider(event):
            asked.append(event.request_id)
            seen.append(mate_held_rules.call_is_held())
            return False

        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script())
        _run(p, r, decider=decider, **rung)
        if held:
            # Marked held, so YOLO or an auto source in the decider cannot answer it.
            assert asked == ["rq1"] and p.approved == [] and p.rejected == ["rq1"]
            assert seen == [True]
        else:
            assert asked == [] and p.approved == ["rq1"]

    @pytest.mark.parametrize(
        "rung",
        [
            {"approval_mode": APPROVAL_AUTO},
            {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_tool": lambda ev: True},
            {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_session": lambda: True},
        ],
        ids=["auto", "auto-approve-tool", "session-trust"],
    )
    @pytest.mark.parametrize("decided", [True, False], ids=["decider", "no-decider"])
    @pytest.mark.parametrize("edition", ["lts", "oss"])
    @pytest.mark.parametrize("tool_id", ["web_fetch", "disclose_context"])
    def test_an_org_ask_on_a_kas_web_call_is_never_auto_approved(
        self, monkeypatch, rung, decided, edition, tool_id
    ):
        """``web_ask_rule``: in LTS no auto rung answers KAS's ask on an organisation's
        web rule. A decider is asked as a person's; with none the call is refused. An
        ``oss`` build approves it on that rung as before."""
        from types import SimpleNamespace

        from kiro_crew import mate_held_rules, web_ask_rule

        monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
        monkeypatch.setattr(
            web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: edition == "lts")
        )
        asked: list = []
        seen: list = []

        async def decider(event):
            asked.append(event.request_id)
            seen.append(mate_held_rules.call_is_held())
            return False

        script = [
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                options=[{"id": "approve"}],
                harness_tool_id=tool_id,
                kas_builtin_ids=True,
                kas_managed_ask=True,
            ),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]
        p = _ScriptedProvider(script)
        _run(p, _RecordingRenderer(), decider=decider if decided else None, **rung)
        if edition == "oss":
            assert asked == [] and p.approved == ["rq1"]
        elif decided:
            assert asked == ["rq1"] and seen == [True] and p.approved == []
        else:
            assert p.approved == [] and p.rejected == ["rq1"]


class _SteerRecordingProvider(_ScriptedProvider):
    """A provider that can be steered; records every wire call in order."""

    def __init__(self, events, *, supports_steer=True, steer_exc=None):
        super().__init__(events)
        self.supports_steer = supports_steer
        # The deny paths read the refusal answer; a steer-capable double has both.
        self.supports_refusal_steer = supports_steer
        self.calls: list[tuple[str, str]] = []
        self._steer_exc = steer_exc

    async def steer(self, message, *, origin: str = "user"):
        self.calls.append(("steer", message))
        if self._steer_exc is not None:
            raise self._steer_exc
        return True

    async def approve_tool(self, request_id, *, always=False):
        self.calls.append(("approve_tool", request_id))
        await super().approve_tool(request_id, always=always)

    async def reject_tool(self, request_id):
        self.calls.append(("reject_tool", request_id))
        await super().reject_tool(request_id)


class _ExpiringDecider:
    """A decider whose prompt expired: denies and records the cause, as every
    shipped channel decider does (see ``ApprovalDecider``)."""

    def __init__(self, cause=DENY_CAUSE_APPROVAL_TIMEOUT):
        self._cause = cause
        self.last_deny_cause = ""

    async def __call__(self, event):
        self.last_deny_cause = self._cause
        return False


class TestApprovalTimeoutInbandNotice:
    """The transport path's mirror of the native Slack handler's timeout arm.

    ``messaging.use_transport`` defaults true, so this TurnDriver is what a
    default install runs: when a channel decider lets its prompt expire, the
    driver must steer the approval-timeout cause into the running turn BEFORE
    it rejects, or the model is handed kiro-cli's "User denied tool execution"
    for a call nobody answered. Ordering, capability gating, best-effort and
    bound are pinned; cancellation mid-steer must still answer the wire.
    """

    def _perm_script(self):
        return [
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title="bash: rm -rf build",
                options=[{"id": "approve"}],
            ),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

    @pytest.mark.asyncio
    async def test_an_expired_prompt_steers_the_cause_before_the_reject(self):
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())
        await TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider()).run(
            "hi"
        )
        assert [c[0] for c in p.calls] == ["steer", "reject_tool"]
        notice = p.calls[0][1]
        # The approval-timeout wording, not the generic policy one.
        assert "expired unanswered" in notice
        assert "went unanswered until its window closed" in notice
        assert "bash: rm -rf build" in notice
        assert p.rejected == ["rq1"]
        # The prompt itself was still rendered first (steer follows the ask).
        assert r.events[0][0] == "prompt_choice"

    @pytest.mark.asyncio
    async def test_a_human_denial_is_not_explained_away(self):
        """A person's Deny is a real decision the generic result describes
        correctly; steering "expired" over it would be a lie."""
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())
        await TurnDriver(
            p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider(cause="")
        ).run("hi")
        assert [c[0] for c in p.calls] == ["reject_tool"]

    @pytest.mark.asyncio
    async def test_an_undeliverable_prompt_steers_the_cause_before_the_reject(self):
        """An approval prompt that could not reach the operator steers the
        undeliverable cause, not the generic deny, so the model knows
        the host blocked it and can explain the constraint."""
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())
        await TurnDriver(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            decider=_ExpiringDecider(cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE),
        ).run("hi")
        assert [c[0] for c in p.calls] == ["steer", "reject_tool"]
        notice = p.calls[0][1]
        assert "could not be delivered" in notice
        assert "bash: rm -rf build" in notice
        assert p.rejected == ["rq1"]

    @pytest.mark.asyncio
    async def test_a_plain_callable_decider_denies_without_a_cause(self):
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())

        async def decider(event):
            return False

        await TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=decider).run("hi")
        assert [c[0] for c in p.calls] == ["reject_tool"]

    @pytest.mark.asyncio
    async def test_no_steer_when_the_provider_cannot_be_steered(self):
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script(), supports_steer=False)
        await TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider()).run(
            "hi"
        )
        assert [c[0] for c in p.calls] == ["reject_tool"]

    @pytest.mark.asyncio
    async def test_reject_still_sent_when_the_steer_raises(self):
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script(), steer_exc=RuntimeError("wire down"))
        await TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider()).run(
            "hi"
        )
        assert ("reject_tool", "rq1") in p.calls

    @pytest.mark.asyncio
    async def test_a_hanging_steer_is_cut_by_the_bound(self, monkeypatch):
        """Only the bound can get past a steer that never returns, so this pins
        the bound itself, not merely the swallow."""
        monkeypatch.setattr(driver, "STEER_NOTICE_BOUND_SECS", 0.05)
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())

        async def _hanging_steer(message, *, origin: str = "user"):
            p.calls.append(("steer", message))
            await asyncio.Event().wait()

        p.steer = _hanging_steer  # type: ignore[method-assign]
        await finished(
            TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider()).run(
                "hi"
            ),
            "the bounded steer's turn",
        )
        assert [c[0] for c in p.calls] == ["steer", "reject_tool"]

    @pytest.mark.asyncio
    async def test_cancellation_during_the_steer_still_answers_the_wire(self, monkeypatch):
        """A REAL task cancel while parked in the steer: the shielded reject must
        still reach the wire before the cancellation re-raises, or the
        subprocess blocks on the unanswered permission forever -- and the denial
        must still be audited, because the re-raise skips the normal path's
        SEL row and a rejection that reached the wire but not the audit trail is
        a gap in a security control."""
        audited: list[dict] = []

        class _Sel:
            def log_api_access(self, **kw):
                audited.append(kw)

        monkeypatch.setattr(driver, "sel", lambda: _Sel())
        r = _RecordingRenderer()
        p = _SteerRecordingProvider(self._perm_script())
        parked = asyncio.Event()

        async def _hanging_steer(message, *, origin: str = "user"):
            p.calls.append(("steer", message))
            parked.set()
            await asyncio.Event().wait()

        p.steer = _hanging_steer  # type: ignore[method-assign]
        task = asyncio.create_task(
            TurnDriver(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=_ExpiringDecider()).run(
                "hi"
            )
        )
        await await_until(parked)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task)
        assert ("reject_tool", "rq1") in p.calls
        denied = [a for a in audited if a.get("operation") == "tool_permission"]
        assert len(denied) == 1
        assert denied[0]["outcome"] == "denied"
        assert "request_id=rq1" in denied[0]["resources"]

    def test_the_bound_is_the_shared_constant(self):
        """One number for the dashboard runner, the native Slack arm and this
        driver, so the three surfaces cannot drift."""
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.slack import handler as slack_handler

        assert driver.STEER_NOTICE_BOUND_SECS == STEER_NOTICE_BOUND_SECS
        assert chat_runner._STEER_NOTICE_BOUND_SECS == STEER_NOTICE_BOUND_SECS
        assert slack_handler._STEER_NOTICE_BOUND_SECS == STEER_NOTICE_BOUND_SECS


class TestAutoApproveTool:
    """The injected auto_approve_tool predicate (e.g. auto_approve_subagent_spawn
    for spawn_run) takes precedence over the interactive ladder.

    The predicate receives the PERMISSION EVENT (not the title): the title is
    model-authored, so the production predicate keys on canonical identity
    (``tool_name``/``is_shell``). Both directions are pinned below through the
    real ``build_auto_approve`` builder; flipping any consumer back to a
    title-only check must fail the forged-shell direction.
    """

    def _perm_script(self, title, **event_fields):
        return [
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title=title,
                options=[{"id": "approve"}],
                **event_fields,
            ),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

    @staticmethod
    def _spawn_hook_builder(enabled=True):
        """A ctx_builder double with only the spawn hook flag set."""
        from types import SimpleNamespace

        return SimpleNamespace(hooks=SimpleNamespace(auto_approve_subagent_spawn=enabled))

    def test_predicate_auto_approves_matching_tool(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("spawn_run"))

        async def decider(event):  # would normally be awaited in interactive
            raise AssertionError("decider must not be consulted for auto-approved tool")

        # Even in interactive mode with a live decider, a predicate match
        # approves immediately, without a decider wait or prompt_choice.
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            decider=decider,
            auto_approve_tool=lambda event: (getattr(event, "title", "") or "") == "spawn_run",
        )
        assert p.approved == ["rq1"]
        assert p.rejected == []
        assert not any(e[0] == "prompt_choice" for e in r.events)

    def test_predicate_non_match_falls_through_to_ladder(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("grep"))
        # Predicate does not match -> interactive deny-by-default (no decider).
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=lambda event: (getattr(event, "title", "") or "") == "spawn_run",
        )
        assert p.rejected == ["rq1"]
        assert p.approved == []

    def test_genuine_spawn_run_mcp_event_still_auto_approves(self):
        # Direction 1: a genuine spawn_run MCP call (canonical identity from
        # ``_meta.kiro``, provenance-flagged, served by the crew's own MCP
        # server) keeps unattended fan-out unblocked.
        from kiro_crew.messaging.dispatch import build_auto_approve

        r = _RecordingRenderer()
        p = _ScriptedProvider(
            self._perm_script(
                "spawn_run",
                tool_name="spawn_run",
                mcp_server_name="kirocrew-core",
                mcp_identity_trusted=True,
            )
        )
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=build_auto_approve(self._spawn_hook_builder()),
        )
        assert p.approved == ["rq1"]
        assert p.rejected == []

    def test_shell_event_with_forged_spawn_title_is_not_auto_approved(self):
        # Direction 2 (the issue's attack): a SHELL event whose model-authored
        # title says spawn_run must fall to the ladder, not ride the rung.
        from kiro_crew.messaging.dispatch import build_auto_approve

        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("spawn_run", is_shell=True, shell_classified=True))
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=build_auto_approve(self._spawn_hook_builder()),
        )
        assert p.approved == []
        assert p.rejected == ["rq1"]

    def test_canonical_name_mismatch_with_forged_title_is_not_auto_approved(self):
        # A non-shell tool whose canonical _meta.kiro name is NOT spawn_run
        # cannot borrow the rung by re-titling itself.
        from kiro_crew.messaging.dispatch import build_auto_approve

        r = _RecordingRenderer()
        p = _ScriptedProvider(
            self._perm_script(
                "spawn_run",
                tool_name="artifact_delete",
                mcp_server_name="kirocrew-core",
                mcp_identity_trusted=True,
            )
        )
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=build_auto_approve(self._spawn_hook_builder()),
        )
        assert p.approved == []
        assert p.rejected == ["rq1"]

    def test_session_trust_auto_approves_without_buttons(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("grep"))
        # Per-session trust predicate True -> approve immediately, no prompt.
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_session=lambda: True,
        )
        assert p.approved == ["rq1"]
        assert p.rejected == []
        assert not any(e[0] == "prompt_choice" for e in r.events)

    def test_session_trust_false_falls_through_to_ladder(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("grep"))
        # Not trusted + no decider -> interactive deny-by-default.
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_session=lambda: False,
        )
        assert p.rejected == ["rq1"]
        assert p.approved == []


class TestRedaction:
    def test_credentials_redacted_in_text(self):
        r = _RecordingRenderer()
        value = aws_secret(seed=142)
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"aws_secret_access_key={value}"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        # The raw secret value must not survive into the emitted/accumulated text.
        assert value not in out


class TestStreamCredentialRedaction:
    """A credential split across two EVENT_TEXT_CHUNKs must be redacted — the
    driver routes the stream through StreamRedactor (feed per chunk, flush on
    COMPLETE) so the concatenation never reaches the channel in the clear."""

    def test_credential_split_across_chunks_is_redacted(self):
        r = _RecordingRenderer()
        # A 40-char GitHub token, split down the middle.
        half = len(SECRET) // 2
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"prefix {SECRET[:half]}"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"{SECRET[half:]} suffix"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        # The full token spanned two chunks; neither the whole nor the leading
        # half may survive, and the redaction marker must be present.
        assert SECRET not in out
        assert SECRET[:half] not in out
        assert "[REDACTED: credential]" in out
        # What the renderer actually emitted (what reaches Slack) is clean too,
        # and equals the accumulated return (single redaction pipeline).
        emitted = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert SECRET[:half] not in emitted
        assert emitted == out

    def test_credential_straddling_steering_frame_never_reassembles(self):
        r = _RecordingRenderer()
        # Split literal on purpose so Semgrep does not mistake the synthetic
        # fixture for a hardcoded AWS access key.
        secret = "AKIA" + "1234567890ABCDEF"
        split_at = len("AKIA1234567890")
        p = _ScriptedProvider(
            [
                AcpEvent(
                    kind=EVENT_TEXT_CHUNK,
                    text=(
                        f"prefix {secret[:split_at]}"
                        "[STEERING steer-7e6a4a0d94314d2db: latest]"
                        f"{secret[split_at:]} suffix"
                    ),
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        # Teams and WeCom join every text chunk before sending. Per-chunk
        # assertions miss this regression, so enforce the invariant on exactly
        # the concatenated text those renderers expose.
        joined = "".join(e[1] for e in r.events if e[0] == "text_chunk")
        assert secret not in joined
        assert "STEERING" not in joined
        assert joined == out
        assert ("steer_consumed", "latest") in r.events

    def test_flush_tail_emitted_before_done(self):
        # A credential-class run withheld at the last chunk is flushed (redacted)
        # as a final text_chunk BEFORE the done event, never dropped.
        r = _RecordingRenderer()
        p = _ScriptedProvider(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"tail {SECRET}"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        out = _run(p, r)
        kinds = [e[0] for e in r.events]
        assert kinds[-1] == "done"
        assert "text_chunk" in kinds  # flushed tail emitted before done
        assert SECRET not in out
        assert "[REDACTED: credential]" in out


def _tool(tool_call_id: str = "t1") -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tool_call_id, title="grep", tool_final=False)


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _turn_across_tool(before: list[str], after: list[str]) -> tuple[str, list[tuple]]:
    r = _RecordingRenderer()
    p = _ScriptedProvider(
        [*map(_text, before), _tool(), *map(_text, after)]
        + [AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]
    )
    out = _run(p, r)
    joined = "".join(e[1] for e in r.events if e[0] == "text_chunk")
    assert joined == out
    return joined, r.events


class TestTextAcrossAToolCall:
    """Text written before a tool call is delivered before it, and ends there.

    The redactor holds back each chunk's trailing run, so with nothing at the
    boundary the tail of the pre-tool text was released by the post-tool text,
    glued on and after the tool card: "around that time." + "No logs" read
    "time.No logs" on Slack, and a fence opened after a file edit landed on the
    end of the prose line.
    """

    def test_sentence_before_and_after_a_tool_stay_two_paragraphs(self):
        joined, _ = _turn_across_tool(["I looked around that time."], ["No protocol logs here."])
        assert joined == "I looked around that time.\n\nNo protocol logs here."

    def test_held_tail_still_arrives_after_the_tool_card(self):
        # Residual, pinned: the redactor's held run is released with the next
        # text, so it reaches the renderer on the far side of the card. Joined
        # renderers (Slack's plan-mode stream among them) read it correctly now
        # that the break sits between the two; one that draws the card inline
        # between chunks still shows "time." after it.
        _, events = _turn_across_tool(["I looked around that time."], ["No logs."])
        tool_at = [e[0] for e in events].index("tool_call")
        before = "".join(e[1] for e in events[:tool_at] if e[0] == "text_chunk")
        assert before == "I looked around that "

    def test_fence_after_a_tool_opens_on_its_own_line(self):
        joined, _ = _turn_across_tool(["Changed the examples."], ["```diff\n-old\n+new\n```\n"])
        assert "\n```diff\n" in joined
        assert "examples.```" not in joined

    def test_pre_tool_text_ending_in_a_newline_gets_no_extra_break(self):
        joined, _ = _turn_across_tool(["Checking now.\n"], ["Found it."])
        assert joined == "Checking now.\nFound it."

    def test_post_tool_text_opening_with_a_break_is_left_as_written(self):
        joined, _ = _turn_across_tool(["Checking now."], ["\n\nFound it."])
        assert joined == "Checking now.\n\nFound it."

    def test_a_sentence_continued_across_the_tool_is_not_split(self):
        joined, _ = _turn_across_tool(["Checking the server"], [" and the disk."])
        assert joined == "Checking the server and the disk."

    def test_only_the_first_text_after_the_tool_is_considered(self):
        joined, _ = _turn_across_tool(["Done."], ["Next", "Step"])
        assert joined == "Done.\n\nNextStep"

    def test_no_text_before_the_tool_adds_nothing(self):
        joined, _ = _turn_across_tool([], ["Found it."])
        assert joined == "Found it."

    def test_credential_split_by_a_tool_call_is_redacted_whole(self):
        # Both sides of this join are non-whitespace, so the break rule fires.
        # The redactor must still see the key joined: a break fed in between
        # would let each half pass the scan alone and show both.
        secret = SECRET
        joined, _ = _turn_across_tool([f"key {secret[:14]}"], [f"{secret[14:]} end"])
        assert secret[:14] not in joined
        assert secret[14:] not in joined
        assert "[REDACTED: credential]" in joined

    def test_no_break_once_a_redaction_has_changed_the_output(self):
        # Residual, pinned: once the output differs from the raw text there is
        # no held text to anchor the break on, so the join stays glued.
        secret = SECRET
        joined, _ = _turn_across_tool([f"key {secret} then that time."], ["No logs."])
        assert "[REDACTED: credential]" in joined
        assert joined.endswith("time.No logs.")

    def test_break_waits_while_the_join_is_still_held(self):
        # "time." + "No" is one credential-class run, so the redactor emits
        # nothing until " here." ends it; the break lands when it does.
        joined, _ = _turn_across_tool(["Around that time."], ["No", "thing here."])
        assert joined == "Around that time.\n\nNothing here."

    def test_break_is_placed_when_the_turn_ends_on_the_held_join(self):
        # Nothing terminates the run, so only the end-of-turn flush releases it.
        joined, _ = _turn_across_tool(["See the api_key"], ["Next."])
        assert joined == "See the api_key\n\nNext."


class _SegmentRenderer(_RecordingRenderer):
    """Records the held end of pre-call text apart, and what each call was told."""

    async def on_text_continuation(self, text):
        self.events.append(("continuation", text))

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        self.events.append(("tool_call", tool_call_id, self.tool_text_held))


def _segments(events: list[AcpEvent]) -> list[tuple]:
    r = _SegmentRenderer()
    _run(_ScriptedProvider([*events, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]), r)
    return [e for e in r.events if e[0] != "done"]


class TestHeldRunEndsThePreCallText:
    """The run the redactor held at a tool call is the END of the text before it.

    Slack keeps each tool step's text apart (narration folds into the step, the
    reply is only the text after the last step), so it has to know that
    "overlay." released after the call belongs before it. The driver says so:
    the call carries ``text_held`` and the run comes back as a
    ``continues_segment`` chunk ahead of the text after the call.
    """

    def test_the_held_run_comes_back_flagged_ahead_of_the_next_text(self):
        events = _segments(
            [_text("Let me find where the CLI writes the local overlay."), _tool("a")]
            + [_text("It is config.local.json.")]
        )
        assert events[:3] == [
            ("text_chunk", "Let me find where the CLI writes the local "),
            ("tool_call", "a", True),
            ("continuation", "overlay."),
        ]
        after = "".join(e[1] for e in events[3:] if e[0] == "text_chunk")
        assert after == "\n\nIt is config.local.json."

    def test_nothing_held_means_nothing_pending(self):
        events = _segments([_text("Checking now.\n"), _tool("a"), _text("Found it.")])
        assert ("tool_call", "a", False) in events
        assert not [e for e in events if e[0] == "continuation"]

    def test_a_second_call_before_any_text_keeps_the_first_run(self):
        events = _segments([_text("Reading both files."), _tool("a"), _tool("b"), _text("Done.")])
        assert events == [
            ("text_chunk", "Reading both "),
            ("tool_call", "a", True),
            ("tool_call", "b", True),
            ("continuation", "files."),
            ("text_chunk", "\n\nDone."),
        ]

    def test_a_turn_that_ends_on_the_call_still_closes_the_run(self):
        events = _segments([_text("Started the deploy."), _tool("a")])
        assert events[-1] == ("continuation", "deploy.")

    def test_a_redaction_across_the_join_closes_the_run_empty(self):
        # The run cannot be told apart once a redaction spans it, so the
        # earlier text ends as it stands and the redacted text goes after.
        secret = SECRET
        events = _segments([_text(f"key {secret[:14]}"), _tool("a"), _text(f"{secret[14:]} end")])
        assert ("continuation", "") in events
        after = "".join(e[1] for e in events if e[0] == "text_chunk")
        assert secret[:14] not in after and "[REDACTED: credential]" in after

    def test_text_joining_the_pending_run_hands_it_to_the_next_call(self):
        # "Done." joins the held "overlay." (no space between), so nothing is
        # released before call b. The run cannot be split out then, so a's
        # text ends as it stands and the joined run is b's -- never the reply's.
        events = _segments(
            [_text("Writing the overlay."), _tool("a"), _text("Done."), _tool("b")]
            + [_text("All good.")]
        )
        calls = [e for e in events if e[0] == "tool_call"]
        assert calls == [("tool_call", "a", True), ("tool_call", "b", True)]
        conts = [e[1] for e in events if e[0] == "continuation"]
        assert conts == ["", "overlay.Done."], events
        after = "".join(e[1] for e in events[events.index(("continuation", "overlay.Done.")) :])
        assert "All good." in after and "Done." not in after.replace("overlay.Done.", "", 1)

    def test_joined_text_is_unchanged_for_renderers_that_join(self):
        # The default continuation hook joins the run back in place.
        joined, _ = _turn_across_tool(["I looked around that time."], ["No logs."])
        assert joined == "I looked around that time.\n\nNo logs."


_PLACEHOLDER = (
    "(No assistant response was recorded for the preceding turn. This "
    "placeholder was inserted automatically to preserve message "
    "alternation \u2014 it is not a reply the assistant produced.)"
)


def _placeholder_turn(events: list[AcpEvent]) -> tuple[str, list[tuple], TurnDriver]:
    r = _RecordingRenderer()
    d = TurnDriver(
        _ScriptedProvider([*events, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]), r
    )
    out = asyncio.run(d.run("hello"))
    assert "".join(e[1] for e in r.events if e[0] == "text_chunk") == out
    return out, r.events, d


class TestAlternationPlaceholderAtTurnStart:
    """The backend's alternation placeholder a turn opens with is never posted.

    A turn that ended on a tool result leaves the backend's history with no
    assistant message after it, and the backend fills the gap with a placeholder
    the model then repeats as the first text of a later turn. A channel posted
    it as the reply; the dashboard runner already held and dropped it.
    """

    def test_the_placeholder_split_across_chunks_is_dropped_and_the_reply_kept(self):
        out, _, _ = _placeholder_turn(
            [_text(_PLACEHOLDER[:20]), _text(_PLACEHOLDER[20:]), _text("\n\nDone.")]
        )
        assert out == "Done."

    def test_a_turn_that_is_only_the_placeholder_takes_the_empty_reply_notice(self):
        out, events, d = _placeholder_turn([_text(_PLACEHOLDER[:50]), _text(_PLACEHOLDER[50:])])
        assert out == ""
        assert [e for e in events if e[0] == "text_chunk"] == []
        assert d.empty_turn_notice == driver.EMPTY_TURN_NOTICE

    def test_a_tool_call_ends_the_placeholder_segment(self):
        out, events, _ = _placeholder_turn([_text(_PLACEHOLDER), _tool("a"), _text("Found it.")])
        assert out == "Found it."
        assert [e[0] for e in events][:2] == ["tool_call", "text_chunk"]

    @pytest.mark.parametrize(
        "chunks",
        [["(No assistant", " here, but the build passed."], ["(No assistant"]],
        ids=["diverges", "turn-ends-on-a-prefix"],
    )
    def test_text_that_only_opens_like_the_placeholder_is_delivered_whole(self, chunks):
        out, _, _ = _placeholder_turn([_text(c) for c in chunks])
        assert out == "".join(chunks)


class TestToolGateEnforcement:
    """The PreToolUse security gate (sensitive-path keystone + governance
    ceiling + deny-list) must hard-DENY BEFORE the auto/trust/YOLO ladder, so a
    governance/sensitive-path deny can never be overridden. Mirrors native
    handle_message's hooks.on_tool_call gate."""

    def _perm(self):
        return [
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title="fs_write",
                options=[{"id": "approve"}],
            ),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

    def test_deny_overrides_auto_approve_mode(self):
        # APPROVAL_AUTO would auto-approve, but a gate DENY must reject first.
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(p, r, approval_mode=APPROVAL_AUTO, tool_gate=lambda ev: "deny")
        assert p.rejected == ["rq1"]
        assert p.approved == []

    def test_deny_overrides_session_trust(self):
        # Per-session Trust (or YOLO) must NOT be able to override a hard deny.
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_session=lambda: True,
            tool_gate=lambda ev: "deny",
        )
        assert p.rejected == ["rq1"]
        assert p.approved == []

    def test_deny_overrides_spawn_auto_approve(self):
        # The spawn auto-approve predicate must not override a gate deny either.
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=lambda event: True,
            tool_gate=lambda ev: "deny",
        )
        assert p.rejected == ["rq1"]
        assert p.approved == []

    def test_gate_auto_approve_approves(self):
        # A hook auto-approve (e.g. read-only) approves without buttons.
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(p, r, approval_mode=APPROVAL_INTERACTIVE, tool_gate=lambda ev: "auto_approve")
        assert p.approved == ["rq1"]
        assert p.rejected == []

    def test_gate_passthrough_falls_to_ladder(self):
        # Passthrough ("") defers to the approval ladder (auto → approve).
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(p, r, approval_mode=APPROVAL_AUTO, tool_gate=lambda ev: "")
        assert p.approved == ["rq1"]
        assert p.rejected == []

    def test_no_gate_preserves_prior_behavior(self):
        # Without a gate, the ladder still governs (auto → approve).
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm())
        _run(p, r, approval_mode=APPROVAL_AUTO)
        assert p.approved == ["rq1"]


class TestDenyAllTools:
    """``deny_all_tools`` is for a turn driven by someone the channel does not
    trust as its operator, which the approval ladder cannot express on its own:
    the PreToolUse hook's ``auto_approve`` verdict and the Trust/YOLO predicates
    both approve and short-circuit BEFORE the ladder is consulted. So this has to
    beat every one of them, and each is asserted separately rather than trusting
    one representative case.
    """

    def _perm_script(self, title):
        return [
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title=title,
                tool_kind="read",
                options=[{"id": "approve"}],
            ),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

    def test_it_beats_the_hook_auto_approve_verdict(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("grep"))
        _run(
            p,
            r,
            approval_mode=APPROVAL_AUTO,
            tool_gate=lambda ev: "auto_approve",
            deny_all_tools=True,
        )
        assert p.rejected == ["rq1"] and p.approved == []

    def test_it_beats_the_auto_approve_predicate(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("spawn_run"))
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_tool=lambda event: True,
            deny_all_tools=True,
        )
        assert p.rejected == ["rq1"] and p.approved == []

    def test_it_beats_session_trust(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("bash"))
        _run(
            p,
            r,
            approval_mode=APPROVAL_INTERACTIVE,
            auto_approve_session=lambda: True,
            deny_all_tools=True,
        )
        assert p.rejected == ["rq1"] and p.approved == []

    def test_it_beats_auto_mode(self):
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("bash"))
        _run(p, r, approval_mode=APPROVAL_AUTO, deny_all_tools=True)
        assert p.rejected == ["rq1"] and p.approved == []

    def test_it_renders_no_prompt(self):
        """No decision is being asked for, so no question should appear."""
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("bash"))

        async def decider(_event):
            return True

        _run(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=decider, deny_all_tools=True)
        assert p.rejected == ["rq1"]
        assert not any(e[0] == "prompt_choice" for e in r.events)

    def test_the_default_changes_nothing(self):
        """Every existing adopter must be byte-identical: the flag defaults off."""
        r = _RecordingRenderer()
        p = _ScriptedProvider(self._perm_script("bash"))
        _run(p, r, approval_mode=APPROVAL_AUTO)
        assert p.approved == ["rq1"] and p.rejected == []


class TestPromptChoiceNamesItsOwnTool:
    """A security prompt must name the tool IT asks about.

    A renderer that reconstructs the name from the last ``tool_call`` it saw and
    never clears it names the PREVIOUS tool when a permission arrives without its
    own titled tool call. That breaks informed consent, so the name (and the
    purpose of the matching tool call) travel on the prompt event itself.
    """

    async def _decider(self, event):
        return True

    def _drive(self, script):
        r = _RecordingRenderer()
        p = _ScriptedProvider(script)
        _run(p, r, approval_mode=APPROVAL_INTERACTIVE, decider=self._decider)
        return [e for e in r.events if e[0] == "prompt_choice"]

    def test_the_permission_title_reaches_the_renderer(self):
        prompts = self._drive(
            [
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title="fs_write",
                    options=[{"id": "approve"}],
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert prompts, "no prompt_choice was dispatched"
        assert prompts[0][3] == "fs_write", (
            "the prompt carried no tool title, so a renderer can only guess the "
            "name from an earlier tool_call, which may be a different tool"
        )

    def test_a_later_permission_does_not_inherit_the_earlier_tool_name(self):
        """The exact shape of the defect: two tools, one titled permission each."""
        prompts = self._drive(
            [
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="fs_read"),
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title="fs_read",
                    tool_call_id="t1",
                    options=[{"id": "approve"}],
                ),
                # No tool_call precedes this one: the renderer's remembered name is
                # still fs_read, but the request is about execute_bash.
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq2",
                    title="execute_bash",
                    tool_call_id="t2",
                    options=[{"id": "approve"}],
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert [pr[3] for pr in prompts] == ["fs_read", "execute_bash"]

    def test_the_purpose_is_paired_by_tool_call_id_not_by_recency(self):
        """Purpose comes from the tool_call sharing the id, never the latest one."""
        prompts = self._drive(
            [
                AcpEvent(
                    kind=EVENT_TOOL_CALL,
                    tool_call_id="t1",
                    title="fs_read",
                    tool_purpose="Reading the config",
                ),
                AcpEvent(
                    kind=EVENT_TOOL_CALL,
                    tool_call_id="t2",
                    title="execute_bash",
                    tool_purpose="Deleting the backups",
                ),
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title="fs_read",
                    tool_call_id="t1",
                    options=[{"id": "approve"}],
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert prompts[0][3] == "fs_read"
        assert (
            prompts[0][4] == "Reading the config"
        ), "the prompt showed a purpose belonging to a different tool call"

    def test_an_unknown_tool_call_id_yields_no_purpose_rather_than_a_stale_one(self):
        prompts = self._drive(
            [
                AcpEvent(
                    kind=EVENT_TOOL_CALL,
                    tool_call_id="t1",
                    title="fs_read",
                    tool_purpose="Reading the config",
                ),
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title="execute_bash",
                    tool_call_id="t-unseen",
                    options=[{"id": "approve"}],
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert prompts[0][3] == "execute_bash"
        assert prompts[0][4] == ""

    def test_the_title_is_redacted_like_every_other_model_authored_string(self):
        """The title is agent-authored and reaches the chat, so it is screened."""
        prompts = self._drive(
            [
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title=f"curl {SECRET}",
                    options=[{"id": "approve"}],
                ),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert SECRET not in prompts[0][3]


def _drain_text(*chunks: str) -> tuple[str, list[str]]:
    """Feed *chunks* through the marker filter and split what came out.

    Returns the visible text and the steer payloads, so a test can assert on
    both halves: nothing that keeps prose is worth anything if it also stops
    consuming real markers.
    """
    parser = driver._SteeringMarkerFilter()
    frames: list[tuple[str, str]] = []
    for chunk in chunks:
        frames.extend(parser.feed(chunk))
    frames.extend(parser.flush())
    return (
        "".join(payload for kind, payload in frames if kind == "text"),
        [payload for kind, payload in frames if kind == "steer"],
    )


class TestProseMentioningSteeringSurvives:
    """Starting with the sentinel is not the same as being a marker.

    `_SteeringMarkerFilter` held any tail that began `[STEERING` until it found
    a `]`, and deleted it at flush if none arrived. That is a locate-by-substring
    decision: the same sentence survived if the writer happened to type a `]`
    later and vanished if they did not, so an agent explaining the steering
    protocol lost the rest of its message on every channel the driver feeds
    (Discord, Telegram, WhatsApp).

    The tail is now judged by the GRAMMAR the marker actually has. A tail that can
    still extend into `[STEERING steer-<id>]` is held, exactly as before; one that
    has already diverged is prose and is handed on. This is the same rule
    `constants.split_trailing_protocol_suffix` applies downstream — and it was
    only reachable there because the driver upstream had already deleted the text.
    """

    PROSE = [
        "Use the [STEERING protocol to redirect",
        "see [STEERING acknowledgment format",
        # The exact string `test_unfinished_marker_prefix_grammar.py` pins as
        # visible at the renderer. The driver runs first, so that contract was
        # being negated before the renderer ever saw the text.
        "The [STEERING acknowledgment renders as a chip",
    ]

    @pytest.mark.parametrize("text", PROSE)
    def test_an_unclosed_steering_tail_that_is_prose_is_left_visible(self, text):
        visible, steer = _drain_text(text)
        assert visible == text
        assert steer == []

    @pytest.mark.parametrize("text", PROSE)
    def test_the_same_prose_already_survived_when_a_bracket_closed_it(self, text):
        """The contrast that makes the defect a defect rather than a policy.

        A closed frame that fails `_STEER_MARKER_RE` was already handed on as
        prose. So the only thing separating "your sentence is delivered" from
        "your sentence is deleted" was a `]` somewhere later in the stream —
        which is not a property of the text's meaning.
        """
        closed = text + " ] and the rest"
        visible, steer = _drain_text(closed)
        assert visible == closed
        assert steer == []

    def test_prose_split_across_provider_chunks_still_survives(self):
        """The hold happens mid-stream, so the split is where the bug lived."""
        visible, steer = _drain_text("see [STEER", "ING acknowledgment format")
        assert visible == "see [STEERING acknowledgment format"
        assert steer == []

    def test_a_whole_text_strip_keeps_long_unclosed_prose(self):
        """``strip_steering_markers`` reads a finished text, so an unclosed
        ``[Steering`` prose tail longer than the marker bound stays, and a marker
        deep inside a long text still goes."""
        prose = "Turn the [Steering wheel left, " + "x" * 20_000
        assert driver.strip_steering_markers(prose) == prose
        straddling = "a" * 4090 + "[STEERING steer-83cc1f2a: done]" + "b"
        assert driver.strip_steering_markers(straddling) == "a" * 4090 + "b"

    @pytest.mark.parametrize(
        "answer",
        ["[", "[S", "[steer", "see [STEERING", "see [STEERING steer-83cc1f2a: half"],
    )
    def test_a_whole_text_strip_keeps_an_unclosed_tail(self, answer):
        """A finished answer ending in a marker prefix is the answer's own text:
        only complete frames go, and nothing is held back for a later chunk."""
        assert driver.strip_steering_markers(answer) == answer

    def test_a_whole_text_strip_counts_from_the_original_text(self):
        """``ß`` upper-cases to two letters, so a strip that indexed the
        upper-cased copy would cut the wrong span."""
        text = "Straße [steering steer-83cc1f2a: ok] end"
        assert driver.strip_steering_markers(text) == "Straße  end"

    def test_channel_replay_still_drops_a_cut_marker(self):
        """The channel path keeps the stream filter's fail-closed flush."""
        assert driver.sanitize_channel_replay_text("ok [STEERING steer-83cc1f2a: half") == "ok "


class TestRealMarkersAreStillConsumed:
    """Negative controls. A filter that kept prose by keeping everything would
    leak control frames to the channel, which is the failure this class exists
    to prevent — so each case below has to keep working unchanged."""

    @pytest.mark.parametrize(
        "chunks",
        [
            ("before [STEERING steer-4a2f: pause] after",),
            # The recognizer is IGNORECASE, so the prefix probe beside it must be
            # too: a probe that judged these prose would EMIT half a control frame.
            ("before [STEERING STEER-4A2F: pause] after",),
            ("before [steering steer-4a2f: pause] after",),
            # Split inside the id: the classic reason the filter buffers at all.
            ("before [STEERING steer-4a", "2f: pause] after"),
        ],
    )
    def test_a_marker_is_consumed_and_never_reaches_the_text(self, chunks):
        visible, steer = _drain_text(*chunks)
        assert visible == "before  after"
        assert steer == ["pause"]

    @pytest.mark.parametrize(
        "text",
        [
            "before [STEERING steer-4a2f",
            "before [STEERING steer-",
            "tail [STEE",
            # Prose by intent, but every byte of it could still extend into a
            # marker, so it is held and dropped -- correctly. The rule is about
            # what the grammar admits, not about what the writer meant.
            "id prefix, as in [STEERING steer",
        ],
    )
    def test_a_marker_the_stream_was_cut_inside_is_still_dropped(self, text):
        """Fail-closed is preserved: a tail that could still have become a marker
        is dropped at flush rather than emitted. Half a control frame on a channel
        is worse than a lost fragment, and unlike the prose above this text really
        was on its way to being a marker."""
        visible, steer = _drain_text(text)
        assert visible == text.split("[")[0]
        assert steer == []

    def test_an_oversized_unterminated_marker_still_enters_drop_mode(self):
        """The 16 KiB ceiling is checked before the grammar probe, so an
        adversarial buffer cannot make the export re-scan a growing string."""
        visible, steer = _drain_text("[STEERING steer-" + "a" * 20_000)
        assert visible == ""
        assert steer == []


class TestTheTwoSpellingsOfTheGrammarAgree:
    """The recognizer and the prefix probe are one grammar written once.

    `_STEER_TAIL_PREFIX_RE` is compiled from `constants._STEERING_TAIL_PREFIX_RE`'s
    pattern precisely so the marker grammar has a single source. This pins the
    relationship that makes that safe, which a shared string alone does not: every
    cut point of anything the recognizer accepts must be admitted by the probe.
    Miss one and the filter emits half a real marker; admit too much and prose is
    held. `IGNORECASE` is one axis on which the two spellings can silently
    diverge, so this pins them together.
    """

    ACCEPTED = [
        "[STEERING steer-4a2f]",
        "[STEERING steer-4a2f: pause]",
        "[STEERING steer-4a2f-9b1c: stop and re-plan]",
        "[STEERING STEER-4A2F: pause]",
        "[steering steer-4a2f]",
        "[STEERING  steer-4a2f  :  spaced  ]",
    ]

    @pytest.mark.parametrize("marker", ACCEPTED)
    def test_no_chunk_split_of_an_accepted_marker_leaks(self, marker):
        """The property in the form that actually matters: split an accepted
        marker at every byte and no part of it may reach the text."""
        assert (
            driver._STEER_MARKER_RE.match(marker) is not None
        ), "the corpus entry is not actually accepted, so it pins nothing"
        for cut in range(len(marker) + 1):
            visible, steer = _drain_text(marker[:cut], marker[cut:])
            assert visible == "", f"a split at byte {cut} leaked {visible!r}"
            assert len(steer) == 1, f"a split at byte {cut} lost the marker"

    @pytest.mark.parametrize("marker", ACCEPTED)
    def test_every_prefix_past_the_sentinel_is_admitted_by_the_probe(self, marker):
        """The regex half of the same property, stated where the probe applies.

        Cuts shorter than `[STEERING` never reach it -- the drain answers those
        from its own partial-sentinel branch -- so asserting on them would pin a
        contract this regex does not have. From the sentinel onward the probe is
        the only thing standing between a buffered fragment and the channel.
        """
        for cut in range(len(driver._STEER_PREFIX), len(marker)):
            prefix = marker[:cut]
            assert (
                driver._STEER_TAIL_PREFIX_RE.match(prefix) is not None
            ), f"the probe would call {prefix!r} prose and emit part of a marker"

    def test_the_probe_can_actually_refuse(self):
        """Guard the guard: a probe that admitted everything would satisfy the
        test above and restore the deletion this change removes."""
        assert driver._STEER_TAIL_PREFIX_RE.match("[STEERING acknowledgment") is None

    def test_the_driver_and_the_renderer_read_the_same_prose_the_same_way(self):
        """Cross-layer pin. `split_trailing_protocol_suffix` decides the same
        question downstream; a tail either layer calls prose must survive both,
        or the visible contract depends on which one ran first — which is exactly
        how this defect stayed hidden behind a passing renderer test."""
        for text in TestProseMentioningSteeringSurvives.PROSE:
            visible, suffix = split_trailing_protocol_suffix(text)
            assert (visible, suffix) == (text, ""), "the renderer's own view changed"
            assert _drain_text(text)[0] == text


def _compaction_turn(*statuses: str) -> list[AcpEvent]:
    return [AcpEvent(kind=EVENT_COMPACTION_STATUS, text=status) for status in statuses] + [
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")
    ]


class TestCompactionEvidence:
    """``compaction_completed`` tells the dispatcher's settle that the backend
    compacted the session during the run."""

    def test_a_completed_status_is_recorded(self):
        turn = TurnDriver(
            _ScriptedProvider(_compaction_turn("started", "completed")), _RecordingRenderer()
        )
        asyncio.run(turn.run("hello"))
        assert turn.compaction_completed is True

    @pytest.mark.parametrize(
        "statuses",
        [
            pytest.param((), id="no-status"),
            pytest.param(("started",), id="started-only"),
            pytest.param(("started", "failed"), id="failed"),
        ],
    )
    def test_no_completed_status_records_nothing(self, statuses):
        turn = TurnDriver(_ScriptedProvider(_compaction_turn(*statuses)), _RecordingRenderer())
        asyncio.run(turn.run("hello"))
        assert turn.compaction_completed is False

    def test_each_run_starts_clear(self):
        turn = TurnDriver(_ScriptedProvider(_compaction_turn("completed")), _RecordingRenderer())
        asyncio.run(turn.run("one"))
        turn.provider = _ScriptedProvider(_compaction_turn())
        asyncio.run(turn.run("two"))
        assert turn.compaction_completed is False

    def test_it_survives_a_renderer_that_raises_on_the_notice(self):
        class _FailingRenderer(_RecordingRenderer):
            async def on_compaction(self, pct):
                raise RuntimeError("channel down")

        turn = TurnDriver(_ScriptedProvider(_compaction_turn("completed")), _FailingRenderer())
        with pytest.raises(RuntimeError, match="channel down"):
            asyncio.run(turn.run("hello"))
        assert turn.compaction_completed is True
