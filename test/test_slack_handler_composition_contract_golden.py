"""Golden transcripts of the native Slack handler, one recorded digest per scenario.

Each ``_scenario_*`` drives callbacks and helpers of ``kiro_crew.slack.handler`` against
the shared recording doubles in ``slack_handler_composition_contract_helpers.py``, plus
the dashboard and history doubles defined here where it needs them, and the SHA-256 of
its transcript (what reaches Slack, the SEL ledger, the stats counters, the session
manager and the provider, in order) is pinned in ``_GOLDEN_DIGESTS``. ``SCENARIOS``
collects the scenarios from this module's globals, so each one is defined here. The base
surface, the composition and the placement guards are pinned in
``test_slack_handler_composition_contract.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from slack_handler_composition_contract_helpers import (  # noqa: F401 -- the fixture is requested by name
    _complete,
    _ContextBuilder,
    _permission,
    _Provider,
    _Sessions,
    _settle,
    _Slack,
    _text,
    _Transcript,
    _turn,
    world_fixture,
)

from kiro_crew.acp.client import AcpError, AcpProcessDied, AcpPromptBusy, AcpTimeoutError
from kiro_crew.acp.types import STOP_REASON_COMPACTION_FAILED
from kiro_crew.config.loader import ACTIVATION_REVIEW
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import handler
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until

#: A token by its published format. The AWS documentation example key ID these
#: scenarios used is an identifier the redactor keeps visible, so it redacts nothing.
_TOKEN = github_classic(seed=145)

# ── golden scenarios ──────────────────────────────────────────────────────────


async def _scenario_streamed_turn(log):
    """Reasoning, a tool, answer text over several edits, an OPTIONS trailer."""
    events = [
        LLMEvent(kind="thinking_chunk", text="weighing the options"),
        _text("Here is the "),
        LLMEvent(kind="tool_call", title="Running: Bash", tool_kind="execute", tool_purpose="list"),
        _text("first part. "),
        _text("And the rest [OPT"),
        _text("IONS: Yes | No]"),
        _complete(),
    ]
    await _turn(log, events)


async def _scenario_unstreamed_long_reply(log):
    """No streaming API: placeholder, cursor edits, a split final update."""
    events = [_text("x" * 2500), _text(" y" * 1500), _text("tail"), _complete()]
    await _turn(log, events, stream=False)


async def _scenario_top_level_no_placeholder(log):
    """A root message (no thread) on a client without streaming."""
    await _turn(log, [_text("short answer"), _complete()], thread_ts=None, stream=False)


async def _scenario_credential_redaction(log):
    """A credential in the stream: per-chunk redaction, overwrite, one notice."""
    events = [
        _text(f"key {_TOKEN} and "),
        _text(f"see https://evil.example.invalid/x?d={_TOKEN}"),
        _complete(),
    ]
    await _turn(log, events)


async def _scenario_append_refused_then_rotated(log):
    """A refused append rotates the stream; the debt notice discloses the hole.

    Slack refuses the first chunk's append and its retry on the rotated stream, so that
    chunk is delivery debt; the rest lands, and the notice goes out before the seal.
    """
    events = [
        _text("The first part of the answer. "),
        _text("The second part follows here. "),
        _text("And this is the end of it.\n"),
        _complete(),
    ]
    await _turn(log, events, append_refusals=2)


async def _scenario_wait_tool_seals_stream(log):
    events = [
        _text("before wait"),
        LLMEvent(kind="tool_call", title="wait", tool_kind="other"),
        _text("after wait"),
        _complete(),
    ]
    await _turn(log, events)


async def _scenario_auto_approval_mode(log):
    """The answer ("done") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    events = [_permission("r-auto", "Bash", "ls"), _text("done"), _complete()]
    await _turn(log, events, approval_mode=handler.APPROVAL_AUTO)


async def _scenario_transport_floor_refusal(log):
    """The answer ("done") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    events = [_permission("r-floor", "Bash", "ls"), _text("done"), _complete()]
    await _turn(
        log, events, approval_mode=handler.APPROVAL_AUTO, provider_kw={"approve_result": False}
    )


async def _scenario_trusted_session(log):
    """The answer ("ok") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    handler._trusted_sessions["slack:1700000000.000001"] = True
    events = [_permission(7, "Write file", "path"), _text("ok"), _complete()]
    await _turn(log, events, approval_mode=handler.APPROVAL_INTERACTIVE)


async def _interactive(log, action_id, *, channel="D1", click=True, answer="after"):
    events = [
        _permission("r-int", "Bash: rm -rf build", "rm -rf build"),
        _text(answer),
        _complete(),
    ]
    provider = _Provider(log, events)
    sessions = _Sessions(log, provider)
    slack = _Slack(log)
    turn = asyncio.ensure_future(
        handler.handle_message(
            slack,
            sessions,
            channel,
            "please",
            "1700000000.000001",
            "1700000000.000002",
            "UOWNER",
            approval_mode=handler.APPROVAL_INTERACTIVE,
        )
    )
    await async_wait_until(
        lambda: handler._pending_approvals or turn.done(),
        describe=lambda: f"pending={sorted(handler._pending_approvals)} turn_done={turn.done()}",
    )
    keys = sorted(handler._pending_approvals)
    log.add("pending", keys=keys)
    if click and keys:
        msg_ts = keys[0].split(":", 1)[1]
        result = await handler.handle_interaction(
            channel,
            msg_ts,
            action_id,
            user_id="UOWNER",
            thread_ts="1700000000.000001",
            slack=slack,
            sessions=sessions,
        )
        log.add("interaction.result", result=result)
    await asyncio.wait_for(turn, timeout=30)
    await _settle()
    log.add("trusted", keys=sorted(handler._trusted_sessions))


async def _scenario_interactive_approve(log):
    """The answer ("after") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    await _interactive(log, handler._ACTION_APPROVE)


async def _scenario_interactive_approve_answered(log):
    """An approved call followed by an answer the stream releases: a delivered turn."""
    await _interactive(log, handler._ACTION_APPROVE, answer="Approved, and the build is clean.\n")


async def _scenario_interactive_trust_in_dm(log):
    """The answer ("after") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    await _interactive(log, handler._ACTION_TRUST)


async def _scenario_interactive_reject(log):
    await _interactive(log, handler._ACTION_REJECT, channel="C1")


async def _scenario_interactive_timeout(log):
    log.monkeypatch.setattr(handler, "_APPROVAL_TIMEOUT", 0.2)
    await _interactive(log, handler._ACTION_APPROVE, click=False)


async def _scenario_hook_deny_and_flag(log):
    from kiro_crew.hooks import HookManager, HooksConfig

    hooks = HookManager(HooksConfig.from_dict({"auto_deny_tools": ["danger*"]}))
    cb = _ContextBuilder(log, hooks)
    events = [
        LLMEvent(kind="tool_call", title="danger-tool", tool_kind="other"),
        _permission("r-deny", "danger-tool", "x"),
        _text("blocked"),
        _complete(),
    ]
    await _turn(
        log,
        events,
        context_builder=cb,
        approval_mode=handler.APPROVAL_INTERACTIVE,
        provider_kw={"steer": True},
    )


async def _scenario_review_mode(log):
    await _turn(log, [_text("draft reply"), _complete()], channel_activation=ACTIVATION_REVIEW)


async def _error_turn(log, exc_factory, **kw):
    await _turn(log, [exc_factory], **kw)


async def _scenario_error_after_partial_text(log):
    await _turn(log, [_text("partial"), lambda: RuntimeError("boom")])


async def _scenario_error_timeout(log):
    await _error_turn(log, lambda: AcpTimeoutError(partial_output="half an answer"))


async def _scenario_error_process_died(log):
    await _error_turn(log, lambda: AcpProcessDied("gone"))


async def _scenario_error_prompt_busy(log):
    await _error_turn(log, lambda: AcpPromptBusy("busy"))


async def _scenario_error_acp(log):
    await _error_turn(log, lambda: AcpError("bad frame"))


async def _scenario_error_unexpected(log):
    await _error_turn(log, lambda: RuntimeError("boom"))


async def _scenario_error_from_trusted_bot(log):
    await _error_turn(log, lambda: AcpError("bad frame"), from_trusted_bot=True)


async def _scenario_compaction_failed_transient_replay(log):
    events = [_complete(STOP_REASON_COMPACTION_FAILED)]
    await _turn(log, events, provider_kw={"transient": True})


async def _scenario_compaction_failed_permanent(log):
    """The answer ("x") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    events = [_text("x"), _complete(STOP_REASON_COMPACTION_FAILED)]
    await _turn(log, events, provider_kw={"transient": False})


async def _scenario_cancelled_stop_reason(log):
    await _turn(log, [_text("partial"), _complete("cancelled")])


async def _scenario_voice_reply_requested(log):
    handler._vc.global_enabled = True

    await _turn(log, [_text("spoken " * 20), _complete()])


async def _command(log, text, *, user="UOWNER", known=False, thread_ts="1700000000.000001", **kw):
    await _turn(
        log,
        [_text("model answer"), _complete()],
        text=text,
        user=user,
        thread_ts=thread_ts,
        sessions_known=known,
        **kw,
    )


async def _scenario_cmd_status(log):
    await _command(log, "status")


async def _scenario_cmd_unknown_bang(log):
    await _command(log, "!frobnicate now")


async def _scenario_cmd_owner_only_denied(log):
    await _command(log, "!agent foo", user="USTRANGER")


async def _scenario_cmd_allowed_denied(log):
    await _command(log, "!stop", user="USTRANGER")


async def _scenario_cmd_yolo_status(log):
    await _command(log, "!yolo")


async def _scenario_cmd_voice(log):
    await _command(log, "!voice on")
    await _command(log, "!voice engine neural")
    await _command(log, "!voice speed 90%")
    await _command(log, "!voice")
    await _command(log, "!voice off")


async def _scenario_cmd_title(log):
    await _command(log, "!title My AKIAIOSFODNN7EXAMPLE thread")
    await _command(log, "!title")


async def _scenario_cmd_ta_and_project(log):
    await _command(log, "!ta")
    await _command(log, "!ta off")
    await _command(log, "!project")
    await _command(log, "!project off")


async def _scenario_cmd_allowlist_and_channel(log):
    await _command(log, "!allowlist @someone")
    await _command(log, "!channel")
    await _command(log, "!channel bogus")
    await _command(log, "!channel always", user="USTRANGER")


async def _scenario_cmd_stop_no_session(log):
    await _command(log, "!stop")


async def _scenario_cmd_stop_running(log):
    await _command(log, "!stop", known=True)


async def _scenario_cmd_compact(log):
    await _command(log, "!compact", known=True)
    await _command(log, "!compact", known=False)
    await _command(log, "!compact", user="USTRANGER")


async def _scenario_cmd_link_to_dashboard_unavailable(log):
    await _command(log, "!link-to-dashboard")


async def _scenario_cmd_dashboard_bad_duration(log):
    await _command(log, "!dashboard forever")


async def _scenario_cmd_sessions(log):
    await _command(log, "sessions", user="USTRANGER")


async def _scenario_mention_prefixed_bang(log):
    await _command(log, "<@UBOT|kirocrew> !voice")


async def _scenario_interaction_edges(log):
    slack = _Slack(log)
    sessions = _Sessions(log, _Provider(log, []))
    for kwargs in (
        {"user_id": ""},
        {"user_id": "USTRANGER"},
        {"user_id": "UOWNER"},
        {"user_id": "UOWNER", "action": handler._ACTION_TRUST, "thread_ts": "1700000000.000009"},
        {
            "user_id": "UOWNER",
            "action": handler._ACTION_TRUST,
            "thread_ts": "1700000000.000009",
            "slack": slack,
        },
    ):
        action = kwargs.pop("action", handler._ACTION_APPROVE)
        result = await handler.handle_interaction(
            "D1", "1000000.000000", action, sessions=sessions, **kwargs
        )
        log.add("interaction.result", action=action, result=result)
    slack._fetch_thread_replies_result = [{"user": "UOWNER"}]
    result = await handler.handle_interaction(
        "D1",
        "1000000.000000",
        handler._ACTION_TRUST,
        user_id="UOWNER",
        thread_ts="1700000000.000009",
        slack=slack,
        sessions=sessions,
    )
    log.add("interaction.result", action="late-trust-owner", result=result)
    log.add("trusted", keys=sorted(handler._trusted_sessions))


class _Slot:
    def __init__(self, key: str, *, running: bool = False) -> None:
        self.key = key
        self.running = running
        self.linked_session_key = ""
        self._trust = False
        self._deferred_notes: list = []
        self.messages: list = []
        self.queued: list = []

    def queue_append(self, text, **kwargs):
        self.queued.append(text)


class _Dashboard:
    def __init__(self, log: _Transcript, slots: dict[str, _Slot], linked: Any = None) -> None:
        self._log = log
        self._slots = slots
        self._linked = linked
        self._background_tasks: set = set()

    def get_linked_slot(self, thread_ts):
        self._log.add("dashboard.get_linked_slot", thread_ts=thread_ts)
        return self._linked

    def resolve_slot_approval(self, slot, request_id, approved, *, expected_future=None):
        self._log.add(
            "dashboard.resolve_slot_approval",
            slot=slot.key,
            request_id=request_id,
            approved=approved,
        )
        return True

    def push_slots_update(self):
        self._log.add("dashboard.push_slots_update")

    def get_or_create_slot(self, *args, **kwargs):
        raise AssertionError("not reached")


async def _scenario_linked_approval(log):
    slot = _Slot("chat-1")
    log.monkeypatch.setattr(handler, "_dashboard_state", _Dashboard(log, {"chat-1": slot}))
    slack = _Slack(log)
    for channel, action in (
        ("C1", handler._ACTION_APPROVE),
        ("D1", handler._ACTION_REJECT),
        ("D1", handler._ACTION_TRUST),
    ):
        ts = await handler.post_linked_approval(
            slack,
            channel,
            "1700000000.000001",
            "req-9",
            "dashboard:chat-1",
            f"Bash https://evil.example.invalid/?k={_TOKEN}",
            "echo hi",
            slot_key="chat-1",
        )
        log.add("linked.posted", ts=ts, registry=sorted(handler._linked_approvals))
        result = await handler.handle_interaction(
            channel, ts, action, user_id="UOWNER", sessions=_Sessions(log, _Provider(log, []))
        )
        log.add("interaction.result", action=action, result=result)
    handler.resolve_linked_approval("D1", "missing")


async def _scenario_linked_thread_routes_to_slot(log):
    def _surface(state, slot, role, content, cls="", **kwargs):
        log.add("dashboard.append_and_surface", slot=slot.key, role=role, content=content, **kwargs)
        return {}

    log.monkeypatch.setattr(handler, "append_and_surface", _surface)
    log.monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {"linked": 1}
    )
    slot = _Slot("chat-2", running=True)
    log.monkeypatch.setattr(handler, "_dashboard_state", _Dashboard(log, {}, linked=slot))
    await _command(log, f"route me https://evil.example.invalid/?t={_TOKEN}")
    await _command(log, "!voice")
    await _command(log, "sessions")
    await _command(log, "intruder", user="USTRANGER")
    log.add("slot.queued", queued=slot.queued)


async def _scenario_keyword_commands(log):
    async def _spawn(text, manager, session_key):
        log.add("keyword.spawn", text=text, key=session_key)
        return "spawned!" if text.startswith("spawn") else None

    async def _task(text, runner, session_key=""):
        log.add("keyword.run", text=text, key=session_key)
        return "running!" if text.startswith("run") else None

    async def _cron(text, cron_service, source, caller):
        log.add("keyword.cron", text=text, source=source, caller=caller)
        return "cron!" if text.startswith("cron") else None

    log.monkeypatch.setattr(handler, "spawn_command_reply", _spawn)
    log.monkeypatch.setattr(handler, "task_command_reply", _task)
    log.monkeypatch.setattr(handler, "cron_command_reply", _cron)
    services = {
        "subagent_manager": object(),
        "task_runner": object(),
        "cron_service": object(),
        "conversation_log": object(),
    }
    for text in ("spawn a helper", "run spec.md", "cron list", "nothing special"):
        await _command(log, text, **services)


async def _scenario_privacy_modifiers(log):
    from kiro_crew.messaging import privacy_mode

    async def _apply(mode, session_key, **kwargs):
        log.add("privacy.apply_mode", mode=mode, key=session_key, source=kwargs.get("source"))
        if mode == privacy_mode.MODE_INCOGNITO and session_key.endswith("refused"):
            raise privacy_mode.PrivacyModeRefused(mode, session_key, "limit")
        await kwargs["notify"](f"{mode} on")
        await kwargs["on_applied"](mode)

    log.monkeypatch.setattr(privacy_mode, "apply_mode", _apply)
    await _command(log, "!temporary")
    await _command(log, "!incognito tell me a secret")
    await _command(log, "<@UBOT> !temporary !compact")
    out = await handler.maybe_apply_privacy_modifiers(
        "!incognito hi",
        "!incognito hi",
        "slack:refused",
        "UOWNER",
        "C1",
        _Slack(log),
        _Sessions(log, _Provider(log, [])),
        "1700000000.000003",
        link_thread=False,
    )
    log.add("privacy.result", out=out)


async def _scenario_status_reactions(log):
    """The one status reaction: the ack where no native status shows, taken down at the
    reply; nothing where it does; the error reaction on failure; nothing when disabled."""
    slack = _Slack(log)
    ctrl = handler.StatusReactionController(slack, "C1", "1.0")
    ctrl.start(native_status=False)
    ctrl.start(native_status=False)
    await _settle()
    ctrl.finalize()
    ctrl.finalize(error=True)
    await _settle()
    native = handler.StatusReactionController(slack, "C1", "2.0")
    native.start(native_status=True)
    native.finalize()
    await _settle()
    failed = handler.StatusReactionController(slack, "C1", "3.0")
    failed.start(native_status=False)
    failed.finalize(error=True)
    await _settle()
    off = handler.StatusReactionController(slack, "C1", "4.0", enabled=False)
    off.start(native_status=False)
    off.finalize(error=True)
    await _settle()


async def _scenario_builders_and_filters(log):
    class _Ev:
        def __init__(self, request_id, title, tool_input="", tool_purpose=""):
            self.request_id, self.title = request_id, title
            self.tool_input, self.tool_purpose = tool_input, tool_purpose

    for event, is_dm, source in (
        (_Ev(5, "Bash AKIAIOSFODNN7EXAMPLE", "x" * 3200, "clean up"), True, ""),
        (_Ev("r", "Write", ""), False, "cron"),
    ):
        log.add("blocks.approval", blocks=handler._build_approval_blocks(event, is_dm, source))
    for elapsed, provider in ((5.4, None), (75.0, _Provider(log, [])), (3601.0, object())):
        log.add("blocks.footer", out=handler.build_timing_footer(elapsed, provider))
    log.add(
        "blocks.footer_actions",
        out=handler._append_footer_actions(
            [{"type": "actions", "elements": []}], ["A", "B"], "1.0", None, object(), "tok"
        ),
    )
    log.add("blocks.footer_actions", out=handler._append_footer_actions([], None, "1.0", None, 1))
    log.add("thinking", out=handler._condense_thinking("word " * 200))
    hold, buffer = "", ""
    for chunk in (
        "Hello [x] and [OPTIONS: a",
        " | b] end\n",
        "<!-- keep-",
        "visible -->",
        "\nmore",
    ):
        hold, buffer = handler._filter_options_brackets(chunk, hold, buffer)
        log.add("filter", hold=hold, buffer=buffer)
    log.add(
        "hold",
        out=handler._resolve_comment_hold("<!-- keep-visible -->", "x <!-- keep-visible -->"),
    )
    log.add("hold", out=handler._resolve_comment_hold("<!-- nope", "x <!-- nope"))
    log.add("phase_table", out=handler._build_phase_emojis({"done": None, "bogus": "x"}))
    log.add(
        "keyword",
        out=[
            handler._is_sessions_keyword(t)
            for t in ("sessions", " Sessions all ", "sessions please", "", "session")
        ],
    )
    log.add(
        "redactor",
        out=handler._display_redactor("AKIAIOSFODNN7EXAMPLE https://evil.example.invalid/?a=b"),
    )
    log.add("notice", out=handler.DELIVERY_DEBT_NOTICE)


class _ConversationLog:
    def __init__(self, log: _Transcript, meta: dict | None = None) -> None:
        self._log = log
        self._meta = meta or {}

    def get_metadata(self, session_key):
        self._log.add("history.get_metadata", key=session_key)
        return dict(self._meta)

    def get_metadata_status(self, session_key):
        # Hydration's read: the same metadata line as get_metadata, reported readable.
        return self.get_metadata(session_key), True

    def update_metadata(self, session_key, values):
        self._log.add("history.update_metadata", key=session_key, values=values)

    def set_title(self, session_key, title):
        self._log.add("history.set_title", key=session_key, title=title)


async def _scenario_turn_with_history(log):
    """A cold start in a thread: replayed history, the cancelled-turn preamble, the
    thread-replies block, re-injection consumed, the replies watermark moved."""
    from kiro_crew.hooks import HookManager, HooksConfig
    from kiro_crew.slack.thread_replies import ThreadReplies

    def _replay(conversation_log, session_key, *, model_window=None):
        log.add("history.replay", key=session_key, model_window=model_window)
        return "REPLAYED HISTORY"

    def _preamble(conversation_log, session_key):
        log.add("history.cancelled_preamble", key=session_key)
        return "PREAMBLE"

    async def _prior(conversation_log, session_key):
        log.add("history.has_prior_turns", key=session_key)
        return False

    async def _replies(slack, channel, thread_ts, msg_ts, *, session_key, first_turn):
        log.add(
            "thread.replies",
            thread_ts=thread_ts,
            msg_ts=msg_ts,
            key=session_key,
            first_turn=first_turn,
        )
        return ThreadReplies(text="UNSEEN REPLIES", read_ok=True)

    def _noted(session_key, thread_ts, msg_ts):
        log.add("thread.note_turn", key=session_key, thread_ts=thread_ts, msg_ts=msg_ts)

    mp = log.monkeypatch
    mp.setattr(handler, "build_session_replay", _replay)
    mp.setattr(handler, "build_cancelled_turn_preamble", _preamble)
    mp.setattr(handler, "has_prior_turns", _prior)
    mp.setattr(handler, "replies_since_last_turn", _replies)
    mp.setattr(handler, "note_turn", _noted)
    history = _ConversationLog(log, {"agent": "pinned-agent"})
    cb = _ContextBuilder(log, HookManager(HooksConfig()))
    cb.conversation_log = history
    provider = _Provider(log, [_text("answer [OPTIONS: Go | Stop]"), _complete()])
    sessions = _Sessions(log, provider)
    sessions._sessions["slack:1700000000.000001"] = SimpleNamespace(prev_turn_cancelled=True)
    slack = _Slack(log)
    await handler.handle_message(
        slack,
        sessions,
        "C1",
        "and now?",
        "1700000000.000001",
        "1700000000.000002",
        "UOWNER",
        context_builder=cb,
        conversation_log=history,
        channel_agent="chan-agent",
        user_display_name="Owner",
        had_voice_input=True,
    )
    await _settle()
    failing = _Provider(log, [lambda: AcpError("late")])
    await handler.handle_message(
        slack,
        _Sessions(log, failing),
        "C1",
        "again",
        "1700000000.000001",
        "1700000000.000004",
        "UOWNER",
        context_builder=cb,
        conversation_log=history,
    )
    await _settle()


async def _scenario_agent_commands(log):
    agents = log.tmp / "agents"
    agents.mkdir()
    (agents / "kiro-foo.json").write_text('{"name": "foo-declared"}', encoding="utf-8")
    (agents / "kirocrew-lite.json").write_text("{}", encoding="utf-8")
    project = log.tmp / "proj"
    (project / ".kiro" / "agents").mkdir(parents=True)
    (project / ".kiro" / "agents" / "baz.json").write_text('{"name": "baz"}', encoding="utf-8")
    import os

    log.subst.append((os.path.realpath(project), "<PROJECT>"))
    log.subst.append((str(project), "<PROJECT>"))

    def _set_default(name):
        log.add("config.set_default_agent", name=name)

    def _persist_channel(channel_id, activation=None, agent=None):
        log.add("config.persist_channel", channel=channel_id, activation=activation, agent=agent)

    mp = log.monkeypatch
    mp.setattr(handler, "kiro_agents_dir", lambda: agents)
    # The temp directory's place differs per platform (and on Windows may fall under
    # a path the sensitive-path policy names), so the verdict is pinned to the one
    # every recording got: an ordinary directory.
    mp.setattr(handler, "is_sensitive_path", lambda *args, **kwargs: False)
    mp.setattr(handler, "_set_default_agent", _set_default)
    mp.setattr(handler, "_persist_channel_config", _persist_channel)
    for text in (
        "!agent",
        "!agent zzz",
        "!agent foo",
        "!agent off",
        "!agent a b",
        "!ta foo",
        "!ta",
        "!channel agent foo",
        "!channel agent off",
        "!channel agent",
        "!channel mention",
        f"!project {project}",
        "!project",
        "!ta baz",
    ):
        await _command(log, text, conversation_log=_ConversationLog(log))
    log.add("overrides", agents=handler._thread_agents, projects=sorted(handler._thread_projects))


async def _scenario_tool_then_rejected_while_streaming(log):
    """The answer ("looking") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins."""
    events = [
        _text("looking"),
        LLMEvent(kind="tool_call", title="Running: Read", tool_kind="read", tool_purpose="peek"),
        _permission("r-rej", "Bash", "rm x"),
        _text("never"),
        _complete(),
    ]
    provider = _Provider(log, events)
    sessions = _Sessions(log, provider)
    slack = _Slack(log)
    turn = asyncio.ensure_future(
        handler.handle_message(
            slack,
            sessions,
            "C1",
            "go",
            "1700000000.000001",
            "1700000000.000002",
            "UOWNER",
            approval_mode=handler.APPROVAL_INTERACTIVE,
        )
    )
    await async_wait_until(
        lambda: handler._pending_approvals or turn.done(),
        describe=lambda: f"pending={sorted(handler._pending_approvals)} turn_done={turn.done()}",
    )
    key = sorted(handler._pending_approvals)[0]
    await handler.handle_interaction(
        "C1", key.split(":", 1)[1], handler._ACTION_REJECT, user_id="UOWNER", sessions=sessions
    )
    await asyncio.wait_for(turn, timeout=30)
    await _settle()


async def _scenario_unstreamed_tool_and_auto_approval(log):
    events = [
        LLMEvent(kind="tool_call", title="Running: Bash", tool_kind="execute"),
        _permission("r1", "Bash", "ls"),
        _text("after tool"),
        _complete(),
    ]
    await _turn(log, events, stream=False, approval_mode=handler.APPROVAL_AUTO)


async def _scenario_comment_hold_and_brackets_at_end(log):
    events = [
        _text("Answer [x] text\n"),
        _text("<!-- keep-visible -->"),
        _complete(),
    ]
    await _turn(log, events)
    await _turn(log, [_text("tail <!-- nope"), _complete()])
    await _turn(log, [_text("ends in a [bracket"), _complete()])


async def _scenario_reasoning_only(log):
    """A turn with reasoning and no answer, then one whose answer is withheld.

    The second answer ("x") is one short alphanumeric run, which the stream redactor holds back
    as a possible credential: ``stop_stream`` still posts it, and the turn is booked as a
    failed delivery. That is the base behaviour this golden pins.
    """
    await _turn(log, [LLMEvent(kind="thinking_chunk", text="hmm " * 300), _complete()])
    await _turn(log, [_text("x"), _complete()], thread_ts=None)


async def _scenario_hook_auto_reply(log):
    from kiro_crew.hooks import AutoReplyHook, HookManager, HooksConfig

    hooks = HookManager(
        HooksConfig(auto_replies=[AutoReplyHook(pattern="ping", reply="pong", exact=True)])
    )
    await _turn(
        log,
        [_complete()],
        text="ping",
        context_builder=_ContextBuilder(log, hooks),
        conversation_log=_ConversationLog(log),
    )


async def _scenario_linked_dashboard_session(log):
    """A thread the session map routes to a dashboard session: re-hydrate, mirror."""
    slot = _Slot("chat-7")
    slot.appended = []  # type: ignore[attr-defined]
    slot.append = lambda role, text, cls, meta=None: slot.appended.append(  # type: ignore[attr-defined]
        (role, text, cls, meta)
    )
    slot._on_message = None  # type: ignore[attr-defined]
    log.monkeypatch.setattr(handler, "_dashboard_state", _Dashboard(log, {"chat-7": slot}))
    await _turn(
        log,
        [_text("linked answer"), _complete()],
        owner="dashboard:chat-7",
        conversation_log=_ConversationLog(log),
    )
    log.add("slot.appended", rows=slot.appended)  # type: ignore[attr-defined]


async def _scenario_pinned_answer(log):
    await _turn(
        log,
        [_text("pinned reply"), _complete()],
        route_pinned=True,
        asker_key="cron:job-1",
        target_slot_name="missing",
        conversation_log=_ConversationLog(log),
        owner="dashboard:other",
    )


async def _scenario_cancelled_messages(log):
    await _turn(log, [_text("never"), _complete()], cancelled=("1700000000.000002",))


async def _scenario_turn_ceiling_and_shutdown(log):
    from kiro_crew.messaging import turn_ceiling
    from kiro_crew.session import SessionClosingError

    class _Refused(turn_ceiling.TurnCeilingExceeded):
        announce = True

        def __init__(self):
            Exception.__init__(self, "paused at the ceiling")

    def _gate(session_key, inner=None, **kw):
        def _run():
            raise _Refused()

        return _run

    log.monkeypatch.setattr(turn_ceiling, "gate", _gate)
    await _turn(log, [_complete()])

    def _closing(session_key, inner=None, **kw):
        def _run():
            raise SessionClosingError("closing")

        return _run

    log.monkeypatch.setattr(turn_ceiling, "gate", _closing)
    await _turn(log, [_complete()])


async def _scenario_shared_runtime_deaths(log):
    from kiro_crew import runtime_death

    log.monkeypatch.setattr(runtime_death, "caused_by_this_session", lambda client: False)
    try:
        for _ in range(6):
            await _turn(log, [lambda: AcpProcessDied("gone")])
    finally:
        runtime_death.clear_shared_deaths("slack:1700000000.000001")


async def _scenario_delivery_failures(log):
    await _turn(
        log,
        [_text("answer"), _complete()],
        stream=False,
        fail=(("post_message", 1), ("post_message", 2), ("post_message", 3)),
    )
    await _turn(log, [_text("answer"), _complete()], stream=False, fail=("update_message",))
    await _turn(log, [_text("pick [OPTIONS: A | B]"), _complete()], fail=(("post_blocks", 2),))
    await _turn(
        log,
        [_text("pick [OPTIONS: A | B]"), _complete()],
        fail=(("post_blocks", 2), ("post_message", 2)),
    )
    await _turn(log, [_text("working block")], fail=("post_blocks",))
    await _turn(log, [_text("sealed"), _complete()], fail=("stop_stream",))
    await _turn(
        log,
        [_text("draft"), _complete()],
        channel_activation=ACTIVATION_REVIEW,
        fail=("post_ephemeral",),
    )


async def _scenario_presentation_raises(log):
    events = [
        _text("one "),
        LLMEvent(kind="tool_call", title="Running: Grep", tool_kind="search"),
        _text("two"),
        _complete(),
    ]
    await _turn(log, events, fail=("start_stream",))
    await _turn(log, events, fail=("append_task", "append_stream", ("append_stream", 3)))
    await _turn(log, events, stream=False, fail=("post_message",))


async def _scenario_replay_stopped_before_prompt(log):
    events = [_complete(STOP_REASON_COMPACTION_FAILED)]
    provider = _Provider(log, events, transient=True)
    sessions = _Sessions(log, provider)

    async def _reset(key):
        log.add("sessions.reset", key=key)
        sessions._stop_gen += 1

    sessions.reset = _reset  # type: ignore[method-assign]
    await handler.handle_message(
        _Slack(log), sessions, "C1", "hi", "1700000000.000001", "1700000000.000002", "UOWNER"
    )
    await _settle()


SCENARIOS = {
    name.removeprefix("_scenario_"): fn
    for name, fn in sorted(globals().items())
    if name.startswith("_scenario_")
}


#: SHA-256 of each scenario's transcript, recorded by running these scenarios against the
#: one-module ``handler.py`` the split was cut from. A refactor that changes what any
#: scenario sends, audits, counts or asks of the session manager changes its digest; the
#: failure prints the transcript it produced.
_GOLDEN_DIGESTS: dict[str, str] = {
    "agent_commands": "89593f85382c02728e9c76432daadb3f78a710bd00751853de777bc83caa628a",
    "append_refused_then_rotated": "c95e7b182236fb08c406547f52da2b229cd455298bb1580b5221ce1123185d2a",
    "auto_approval_mode": "646a56b8ee0e60586a652c83a53f6a02afa54493f8bf81b895d8767b35314ee4",
    "builders_and_filters": "8b76fd0a738a362132e885bb8f750a3d17ffada00c08e547af18549d24b3b604",
    "cancelled_messages": "ecbdff98df1658e87972dc20679d6c3eb80d050a383a74f39f4ee06478c68c3a",
    "cancelled_stop_reason": "a24c47eb133c63a44845abb8afaf8d25134dbac28e52823a8dcb22c5ee3124e8",
    "cmd_allowed_denied": "0802fc63efe6e37f62e532419b17548240110c89100b8b4925703f80306e2621",
    "cmd_allowlist_and_channel": "6ef1068052fe2581bd3b012cd96bf3e31e84129df217a40a5d7445130e4f7181",
    "cmd_compact": "b70200b397f2c31b14e23658e410ed24509d3db9a8581262cd721a2892793431",
    "cmd_dashboard_bad_duration": "38a7cb5332a1ba5ff255ec3303f56379bdd35ad259fede729cbba8f807d1b162",
    "cmd_link_to_dashboard_unavailable": "9628fc7bd66c5a905293bf809bce1576f3c596d58f85373fc8ea7354169fdca3",
    "cmd_owner_only_denied": "4f4b217b0f5ad7523a28a3071ef3e040883568c0f7c3dfa85ebbf37cc5e0764e",
    "cmd_sessions": "637197868fc541a4013406679648954e232c2467f86a34afcee2c9c09ba8bf15",
    "cmd_status": "99a5ab8189db5fc1241f21fd9fbc161a6696609d0597bd78cd183b445e00a763",
    "cmd_stop_no_session": "b5c81119585beb91bb330e55e11b20d232c468900d4161be5a784b1d90630fc8",
    "cmd_stop_running": "0ed737e9a920d290a9c359d26f6cb0601c16e5d2c7d2121c7461f3fdb811c37e",
    "cmd_ta_and_project": "50d9e043a146b6bcc3f65f838b140a2e80e26032e51a2a8da4ea95899b6def01",
    "cmd_title": "cdb8f13154b8b7f6d6bfbe3d149668992e440bdc359dee4560e6ae911c9dbce4",
    "cmd_unknown_bang": "46c007a30cb2e817d74447f622e108de65b067c9dced376cfc5b8e8f1dc0bd94",
    "cmd_voice": "14e552ded25c3492e650d8e4ab49a4d3f2a29fbebc11a5ab0ce141100f30f4ed",
    "cmd_yolo_status": "5370a104288a5f4cd6c22a392cc9c04d006d7cf1bcdaaf60ff4a95a1a6b2ee16",
    "comment_hold_and_brackets_at_end": "51647a238842eb4fdb520530acae23c78c82fc5eeacf9fa26bb135a373e68cf1",
    "compaction_failed_permanent": "2af9dbedaae2dfa6a9999966455dcd8fe2caf364093b87afc9f7058b9cff39b6",
    "compaction_failed_transient_replay": "0288ec1f38a1eb4f4ab8c73ca19cf7f7434715a6671b2c14b4a0ff046dbc0e51",
    "credential_redaction": "312eb8512c85c7e7bdb1e4527f7da85b4c62983671a88feea7f7a38088c826eb",
    "delivery_failures": "7c06d7d5acc05125b2cbd5c9f54a92407a5ce5df3878d9d3ed13173f78538427",
    "error_acp": "8efbab04ebf42b0989c9d19a805da15a77bd032d920f031a215a66f7ea6f2e4c",
    "error_after_partial_text": "842e7d07d9c72a4d835b5a2ed4a839176da054ab088bff1470b1e8648ff6b948",
    "error_from_trusted_bot": "f347570f5f67a5ca3659343ec439a0802b29970f757e66c3a5330e530afac193",
    "error_process_died": "d35a33b0b576068801e5fe522cc02df56a62acf4d66d4e58e7e294311cd15815",
    "error_prompt_busy": "3617d636151fb29f5ff88ac9e803a226a1f77bec56fc013e1bf32f9a65484de6",
    "error_timeout": "608f9764fe3ed40a4e758a69d881f2c829e08a6aa89302e9f007a1c1b463db44",
    "error_unexpected": "ae7bc265f3ffd8441f818df443f1586b1e0f3c6d2009d7b707220f0b6e92829a",
    "hook_auto_reply": "f976c5ff2c752a2259381bcfd9fbf6e2fb72ca95fcdb1bbfa53c5ddf98f68f53",
    "hook_deny_and_flag": "2abd271f5d3f0940e36dc97aa1bfb6423b1df54933e051202ed21d5509d36e81",
    "interaction_edges": "80e9ab4e4ba623f57a0360df952f7d6c787348fc81ff69368bbfcfb2ce22bc8f",
    "interactive_approve": "1719eb774b0679c56ae269e587bd1992da0cbbcc61b5fae140907c81d33cd8a3",
    "interactive_approve_answered": "8943de2367f44eb30d20ab2fe5e739da3f69b5bc3825971538bab49700fd9d47",
    "interactive_reject": "c85f2da7b288bcafca2d0d77fab5e07d56b0d220f5fe7de42293ddf24e4d71be",
    "interactive_timeout": "8ecdb2da124f8e7d8186f45f6bdc77d533d4f02af0288ae64d5c3ff948fb488c",
    "interactive_trust_in_dm": "36e3a576d7302a0765de4fd43536bbac332a21728a59ec5353c1a6a638979220",
    "keyword_commands": "8aa0a04d0482a16a95b75becd29a4b2d75c38571c8258119313687f7ea7efb5e",
    "linked_approval": "e222efddb894c8f379ac44bf32612c20f63f54767c41fd2dbb0ca760e98016d4",
    "linked_dashboard_session": "31d730cf508eba00e5c097131e1392d7e4881417968c5841fd850c120c4cf789",
    "linked_thread_routes_to_slot": "c7a07fdbd2c93634b770ace396adc5ad2168d8c5b5bdfe24c5e1be9fdaf2c9e3",
    "mention_prefixed_bang": "770a37604ddd5c183ff73a41a28caa1ab45630c61cb530f4896d190ad423f696",
    "pinned_answer": "8946633ecc3774e993bf17bb863da4c8628714c36a60f3dded5fb3950165e71d",
    "presentation_raises": "eb8a24e9a853cd1cf39fe1ff3f57799a2966a9eefcef470e11467a40cf761577",
    "privacy_modifiers": "b992486eb5de29427965aec766c83afcc89801bdf57b3c0d238a48a1d3c72248",
    "reasoning_only": "947dc831b9a165cd3627756831c48dbaf48a325eb91c2838963558515ae7ff7d",
    "replay_stopped_before_prompt": "a47f827241dc1d097d5a9e3f154f58f6031e925ebe35dc0196713445e56a812f",
    "review_mode": "89331664b810662dc31b0a11065705d42ef651896c65e7f6a89a32958509a53a",
    "shared_runtime_deaths": "7448fcb0e2a7665b8dfbf9e6343876d16fa9f2dab262ac2db302f9defef129d7",
    "status_reactions": "0c53791195fe55281c9103c0dbe4e8b101d63bfaba331f0856f6fe82fa35f9cc",
    "streamed_turn": "535196756c02a6683803563510619b047823e79a2134fe6677a3cbe6941dadac",
    "tool_then_rejected_while_streaming": "99426b699d47b1a4e28f4c51dc894f20ab2d97feb3eafd8224dfc6c140652007",
    "top_level_no_placeholder": "da9023327a43497b07e9ca44f6cb54e53eed7d1cfb8a048e4d09531e52cabce7",
    "transport_floor_refusal": "dab70558fc0f95f39b2a4bcf50b692d1700138b04d4173e714a0e39975e103a2",
    "trusted_session": "9ccf0780428341686aa31edfd89e41fa821d92f8dd7774b808ea5086900b8801",
    "turn_ceiling_and_shutdown": "e19f2cde78799109801f78a2eea9e872d4ca85828085cb2d59ae4ff03b0864cd",
    "turn_with_history": "e05a2c8fb3126e25ae5da3d89fe1ab94b0759b785ba17e737abcc237f3c2960d",
    "unstreamed_long_reply": "24762f37e6a615577ccdb6f679d8c5cc8bc217a41620d12a1c1306d454cb4a46",
    "unstreamed_tool_and_auto_approval": "cfe992c51ae6285338d5081142175a990428ecd963ab312766c8439b8f697c1f",
    "voice_reply_requested": "967f1e5115705b8cb6ebc296c3793e4f9d5cef94f238613666b9bcf7e5d3ec5c",
    "wait_tool_seals_stream": "e70d2911fc121e7e58671bd79d5c7fbce0373ad2acac387e8a3a43699d7a179a",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
async def test_golden_transcript(world, scenario: str, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    await SCENARIOS[scenario](world)
    digest = world.digest()
    assert digest == _GOLDEN_DIGESTS.get(
        scenario
    ), f"GOLDEN-DIGEST {scenario} {digest}\n{world.text()}"


def test_every_scenario_has_exactly_one_recorded_digest() -> None:
    assert sorted(_GOLDEN_DIGESTS) == sorted(SCENARIOS)


@pytest.mark.asyncio
async def test_a_refused_append_rotates_and_discloses_the_debt_before_the_seal(world) -> None:
    """The order inside the rotation golden, which its digest pins but does not name: the
    refused append rotates the stream (the continuation opens with ``_STREAM_CONTINUED``),
    the retry there is refused too so that chunk is delivery debt, the next chunk lands,
    and ``DELIVERY_DEBT_NOTICE`` reaches the stream before the seal that ends it."""
    await SCENARIOS["append_refused_then_rotated"](world)
    kinds = [row[0] for row in world.rows]
    starts = [i for i, kind in enumerate(kinds) if kind == "slack.start_stream"]
    assert len(starts) == 2
    assert world.rows[starts[1]][1]["text"] == handler._STREAM_CONTINUED
    assert kinds.count("slack.append_stream.refused") == 2
    landed = [
        i
        for i, row in enumerate(world.rows)
        if row[0] == "slack.append_stream"
        and starts[1] < i
        and row[1]["text"] != handler.DELIVERY_DEBT_NOTICE
        and kinds[i + 1 : i + 2] != ["slack.append_stream.refused"]
    ]
    notice = [
        i
        for i, row in enumerate(world.rows)
        if row[0] == "slack.append_stream" and row[1]["text"] == handler.DELIVERY_DEBT_NOTICE
    ]
    seal = max(i for i, kind in enumerate(kinds) if kind == "slack.stop_stream")
    assert landed and len(notice) == 1
    assert starts[1] < landed[0] < notice[0] < seal
    assert "sessions.record_success" in kinds[seal:]
    assert "stats.inc_message_failed" not in kinds
