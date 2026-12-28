"""A Temporary or Incognito ``slack:`` thread hosts no loop; other keys answer as they did."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from slack_gateway_coverage_helpers import _loop, _slack_nudge_orchestrator

import kiro_crew.slack.gateway as gw
from kiro_crew import (
    autonudge,
    autonudge_authz,
    conductor_patrol,
    llm_helpers,
    mcp_core,
    session_directive,
)
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import AcpPromptBusy
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL, AcpPromptStats
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_authz import LOOP_HOSTING_REFUSED_ERROR as REFUSED
from kiro_crew.dashboard.handlers import autonudge as handlers
from kiro_crew.mcp_tools import control
from kiro_crew.messaging import privacy_mode
from kiro_crew.monitoring.completion import MonitorCompletionHook
from kiro_crew.monitoring.models import MonitorDispatchResult, MonitorState
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.session_map import SessionMap

THREAD = "slack:111.222"
DMS = [("discord", "discord:kirocrew:direct:42"), ("webex", "webex:kirocrew:direct:a@example.com")]
PR = "https://github.com/acme/widgets/pull/456"
BOTH_MODES = pytest.mark.parametrize("mode", ["temporary", "incognito"])
UPDATE = "update_monitor"
FIRE_DENIED = ("monitor_fire", "denied", REFUSED)
ORDINARY_READING = {"enabled": True, "monitor": None, "autonudge_loop": None}
PATCH = {"wake_instructions": "new"}
MONITOR = dict(kind="github_pull_request", target=PR, objective="review_ready", created_ts=0.0)
ARMS = {
    "monitor_start": {"message": f"Watch {PR}", "interval_secs": 600},
    "monitor_watch": {"kind": "github_pull_request", "target": PR, "objective": "review_ready"},
}


@pytest.fixture(autouse=True)
def audits(_floor_monkeypatch):
    """Empty privacy trackers, and the SEL events of the authorizers and the wake captured."""
    events: list[dict] = []
    log = SimpleNamespace(log_tool_invocation=lambda **kw: events.append(kw))
    _floor_monkeypatch.setattr(autonudge_authz, "sel", lambda: log)
    _floor_monkeypatch.setattr(gw, "sel", lambda: log)
    privacy_mode.reset()
    yield events
    privacy_mode.reset()


class _Svc:
    """The loop service calls the authorizers make, recorded."""

    def __init__(self, loop=None):
        self.loop, self.calls = loop, []

    def get_by_slot(self, slot_key):
        return self.loop

    get_by_id = get_by_slot

    async def _record(self, name, kw):
        self.calls.append((name, kw))
        return self.loop or SimpleNamespace(id="l1", slot_key=THREAD, idle_secs=60, max_cycles=0)

    def __getattr__(self, name):
        if name not in ("add", "add_monitor", "update", "update_monitor"):
            raise AttributeError(name)
        return lambda *_args, **kw: self._record(name, kw)


def _state(session_map=None, dm=None):
    """One routable Slack thread and, with *dm*, that channel's running DM transport."""
    sessions = SimpleNamespace(_session_map=session_map, get_channel=lambda k: k == THREAD or None)
    transports = {}
    if dm:
        gate = SimpleNamespace(is_authorized=bool, current_session_key=lambda who: dm[1])
        transports[dm[0]] = SimpleNamespace(dispatcher=gate, is_authorized=gate.is_authorized)
    return SimpleNamespace(_slots={}, sessions=sessions, channel_transports=transports)


def _durable_row(monkeypatch, tmp_path, mode):
    """The restart: the map row records *mode* and the trackers start empty."""
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map._KIRO_SESSIONS_DIR", tmp_path / "kiro")
    session_map = SessionMap()
    session_map.set_flag(THREAD, mode, True)
    if (flush := getattr(session_map, "_flush_task", None)) is not None:
        flush.cancel()
    session_map.flush()
    return session_map


async def _arm(state, key=THREAD, monitor=None, svc=None):
    svc = svc or _Svc()
    result = await autonudge_authz.authorize_and_add_nudge(
        svc=svc, state=state, slot_key=key, message=f"Watch {PR}", source="x", monitor=monitor
    )
    return result, svc


async def _update(state, key=THREAD, svc=None, loop_id="m1"):
    svc = svc or _Svc()
    result = await autonudge_authz.authorize_and_update_monitor(
        svc=svc, state=state, loop_id=loop_id, session_key=key, patch=dict(PATCH), source="x"
    )
    return result, svc


async def _reading(monkeypatch, key):
    monkeypatch.setattr(handlers, "_autonudge_get", _Svc)
    app = web.Application()
    app["state"] = _state()
    request = make_mocked_request(
        "GET", "/api/autonudge/session-monitor", app=app, headers={"X-Session-Key": key}
    )
    request["internal_auth"] = True
    response = await handlers.api_session_monitor_get(request)
    assert response.status == 200
    return json.loads(response.body)


def _wake(monkeypatch, session_map=None):
    """An orchestrator for the Slack wake, and the ``build_message`` kwargs it passes."""
    calls: list[dict] = []

    async def _record(_fn, *args, **kwargs):
        calls.append(kwargs)
        return "MSG", None

    monkeypatch.setattr(gw, "run_in_embed_pool", _record)
    monkeypatch.setattr(gw, "stream_and_collect", AsyncMock(return_value="done"))
    orch = _slack_nudge_orchestrator()
    orch.sessions._session_map = session_map
    return orch, calls


@BOTH_MODES
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.asyncio
async def test_an_arm_in_a_restricted_thread_is_refused(audits, mode, structured):
    """One authorizer serves the agent's tools, the owner's create and restart, the patrol."""
    privacy_mode.mark(mode, THREAD)
    result, svc = await _arm(_state(), monitor=MonitorState(**MONITOR) if structured else None)
    assert result == (None, REFUSED, 403) and svc.calls == []
    assert [(a["outcome"], a["error"]) for a in audits] == [("denied", REFUSED)]


@BOTH_MODES
@pytest.mark.asyncio
async def test_a_structured_update_in_a_restricted_thread_is_refused(audits, mode):
    privacy_mode.mark(mode, THREAD)
    result, svc = await _update(_state())
    assert result == (None, REFUSED, 403) and svc.calls == []
    assert [a["outcome"] for a in audits] == ["invoked", "denied"]


@BOTH_MODES
@pytest.mark.asyncio
async def test_a_mode_set_before_a_restart_is_still_found(monkeypatch, tmp_path, mode):
    session_map = _durable_row(monkeypatch, tmp_path, mode)
    for attempt in (_arm, _update):
        privacy_mode.reset()
        result, svc = await attempt(_state(session_map))
        assert result == (None, REFUSED, 403) and svc.calls == []
    privacy_mode.reset()
    orch, calls = _wake(monkeypatch, session_map)
    assert await orch._fire_slack_nudge(_loop(THREAD)) is False and calls == []


@BOTH_MODES
@pytest.mark.parametrize("attempt", [_arm, _update])
@pytest.mark.asyncio
async def test_an_ordinary_thread_is_admitted_until_it_is_switched(mode, attempt):
    """The store asks the admission check under its lock as the arm or the update commits."""
    result, svc = await attempt(_state())
    assert result[1:] == (None, 200)
    admission = svc.calls[0][1]["admission_check"]
    assert admission() is True
    privacy_mode.mark(mode, THREAD)
    assert admission() is False


@pytest.mark.asyncio
async def test_an_ordinary_thread_is_updated_and_keeps_its_reading(monkeypatch):
    result, svc = await _update(_state())
    assert result[1:] == (None, 200)
    assert [(name, kw["wake_instructions"]) for name, kw in svc.calls] == [(UPDATE, "new")]
    assert await _reading(monkeypatch, THREAD) == ORDINARY_READING


@pytest.mark.asyncio
async def test_a_switch_after_the_update_check_is_refused_under_the_lock(monkeypatch, tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        (loop, _error, _status), _ = await _arm(_state(), monitor=MonitorState(**MONITOR), svc=svc)
        switch = AsyncMock(
            side_effect=lambda _sessions, key: privacy_mode.mark_temporary(key) or ""
        )
        monkeypatch.setattr(autonudge_authz, "slack_thread_hosting_refusal", switch)
        result, _ = await _update(_state(), svc=svc, loop_id=loop.id)
        assert result == (None, "session changed before monitor update committed", 409)
        assert svc.get_by_id(loop.id).monitor.wake_instructions == ""
    finally:
        svc.stop()


@BOTH_MODES
@pytest.mark.parametrize("dm", DMS)
@pytest.mark.asyncio
async def test_a_dm_of_another_channel_answers_as_it_did(monkeypatch, mode, dm):
    privacy_mode.mark(mode, dm[1])
    armed, svc = await _arm(_state(dm=dm), dm[1])
    updated, store = await _update(_state(dm=dm), dm[1])
    assert armed[1:] == (None, 200) and svc.calls[0][1]["admission_check"]() is True
    assert updated[1:] == (None, 200) and store.calls == [(UPDATE, PATCH)]
    assert await _reading(monkeypatch, dm[1]) == ORDINARY_READING


@BOTH_MODES
@pytest.mark.parametrize("tool", sorted(ARMS))
@pytest.mark.asyncio
async def test_the_reading_lets_an_arming_tool_refuse_in_band(monkeypatch, mode, tool):
    privacy_mode.mark(mode, THREAD)
    reading = await _reading(monkeypatch, THREAD)
    assert reading.get("hosting_refusal") == REFUSED
    for seam in ("_autonudge_binding_key", "_structured_monitor_binding_key"):
        monkeypatch.setattr(mcp_core, seam, lambda sk: THREAD)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda *a, **k: THREAD)
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)
    out = getattr(control, tool)(tool, ARMS[tool])
    assert session_directive.decode(out, tool) is None and REFUSED in out


@BOTH_MODES
@pytest.mark.parametrize(
    ("wake", "answer"), [(None, False), ("[Monitor wake]", MonitorDispatchResult.UNAVAILABLE)]
)
@pytest.mark.asyncio
async def test_a_wake_in_a_restricted_thread_runs_no_turn(monkeypatch, audits, mode, wake, answer):
    """A loop armed before the switch: a plain one is skipped and kept, a monitor is ended."""
    privacy_mode.mark(mode, THREAD)
    orch, calls = _wake(monkeypatch)
    orch.autonudge_svc = SimpleNamespace(remove=AsyncMock())
    assert await orch._fire_slack_nudge(_loop(THREAD), wake) is answer
    assert calls == []
    orch.sessions.get_or_create.assert_not_awaited()
    orch.autonudge_svc.remove.assert_not_awaited()
    assert [(a["tool_name"], a["outcome"], a["error"]) for a in audits] == [FIRE_DENIED]


@pytest.mark.parametrize("lands,blocked,fired", [(None, 0, 1), ("acquire", 1, 0), ("build", 0, 0)])
@pytest.mark.asyncio
async def test_a_mode_landing_mid_wake_drops_the_prompt(monkeypatch, lands, blocked, fired):
    """Landed while waiting for the session: built without reads. Either way no turn runs."""
    orch, calls = _wake(monkeypatch)
    build = gw.run_in_embed_pool

    async def _acquire(key, **_kw):
        if lands == "acquire":
            privacy_mode.mark_temporary(key)
        return SimpleNamespace(), True, False

    async def _build(*args, **kwargs):
        if lands == "build":
            privacy_mode.mark_temporary(THREAD)
        return await build(*args, **kwargs)

    orch.sessions.get_or_create = AsyncMock(side_effect=_acquire)
    monkeypatch.setattr(gw, "run_in_embed_pool", _build)
    assert await orch._fire_slack_nudge(_loop(THREAD)) is bool(fired)
    assert [bool(kw.get("blocks_reads")) for kw in calls] == [bool(blocked)]
    assert gw.stream_and_collect.await_count == fired
    orch.sessions.release.assert_called_once_with(THREAD)


@pytest.mark.parametrize("lands", [False, True])
@pytest.mark.asyncio
async def test_a_mode_landing_during_the_fallback_restore_sends_and_posts_nothing(
    monkeypatch, lands
):
    """The real collector: the provider asks the plain wake's gate right before it writes."""
    orch, _calls = _wake(monkeypatch)
    monkeypatch.setattr(gw, "stream_and_collect", llm_helpers.stream_and_collect)
    sent = []

    async def _stream(message, *, prompt_gate, **_kw):
        prompt_gate()
        sent.append(message)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def _restore(_model):
        if lands:
            privacy_mode.mark_temporary(THREAD)

    client = AsyncMock(stream=_stream, set_model=AsyncMock(side_effect=_restore), served_model="fb")
    client.available_models = MagicMock(return_value=[{"modelId": "p"}, {"modelId": "fb"}])
    client._model = "fb"
    setattr(client, llm_helpers.TURN_FALLBACK_ATTR, ("p", "fb"))
    orch.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    assert await orch._fire_slack_nudge(_loop(THREAD)) is not lands
    client.set_model.assert_awaited_once_with("p")
    assert len(sent) == orch.slack.post_message.await_count == (0 if lands else 1)


@pytest.mark.parametrize("wake", [None, "[Monitor wake]"])
@pytest.mark.asyncio
async def test_a_wake_waits_out_a_mode_whose_write_fails(monkeypatch, wake):
    """A failed ``!temporary`` write holds the mode only while its notice goes out."""
    orch, calls = _wake(monkeypatch)
    monkeypatch.setattr(privacy_mode, "sel", MagicMock())
    answers = []

    async def _wake_during_the_notice(_text):
        answers.append(await orch._fire_slack_nudge(_loop(THREAD), wake))

    row = MagicMock(spec=SessionMap, **{"get_flag.return_value": False})
    row.set_flag.side_effect = OSError("read-only")
    with pytest.raises(privacy_mode.PrivacyModeRefused):
        await privacy_mode.apply_mode(
            "temporary",
            THREAD,
            source="slack",
            sessions=SimpleNamespace(_session_map=row),
            notify=_wake_during_the_notice,
        )
    assert answers == [MonitorDispatchResult.BUSY if wake else False] and calls == []
    assert not privacy_mode.is_restricted(THREAD)
    assert await orch._fire_slack_nudge(_loop(THREAD)) is True


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("at", ["authorize", "gate"])
@pytest.mark.asyncio
async def test_a_mode_landing_inside_the_driver_is_refused_at_the_handoff(monkeypatch, at, held):
    """The driver asks the wake's authorization last; the provider asks its gate at the write."""
    orch, _calls = _wake(monkeypatch)
    claim = AsyncMock(return_value=True)
    hook = MonitorCompletionHook("loop-1", "fp", AsyncMock(), authorization_callback=claim)
    orch._monitor_completion_hook = lambda loop: hook
    answers = []

    class _Driver(SimpleNamespace):
        async def run(self, _message):
            answers.append(await self.monitor_completion.authorize())
            self.prompt_gate()
            privacy_mode.mark_temporary(THREAD)
            monkeypatch.setattr(privacy_mode, "is_held", lambda key: held)
            if at == "authorize":
                answers.append(await self.monitor_completion.authorize())
                return ""
            self.monitor_completion.mark_accepted()
            with pytest.raises(Exception) as refused:
                self.prompt_gate()
            assert not isinstance(refused.value, AcpError)
            raise refused.value

    monkeypatch.setattr(gw, "TurnDriver", lambda *_a, **kw: _Driver(**kw))
    monkeypatch.setattr(gw, "build_tool_gate", lambda *_a, **_kw: None)
    result = await orch._fire_slack_nudge(_loop(THREAD), "[Monitor wake]")
    assert result is (MonitorDispatchResult.BUSY if held else MonitorDispatchResult.UNAVAILABLE)
    assert answers == ([True, False] if at == "authorize" else [True])


MONITOR_WAKE = "[Monitor wake]"
STALL = "verdict=unknown; idle_secs=301; silence_timer=builtin: no frame for this call in 301s"
SENT, DENIED = MonitorDispatchResult.DISPATCHED, MonitorDispatchResult.UNAVAILABLE
#: wake, what cuts the turn, the wake's answer, usage rows, credits on the row, drain and SEL order
CUTS = [
    (None, "first", False, 0, None, ["monitor_fire"]),
    (None, "busy", False, 0, None, ["monitor_fire"]),
    (None, "continuation", False, 1, 2.0, ["drain", "monitor_fire"]),
    (None, "third", False, 1, 3.0, ["drain", "monitor_fire"]),
    (None, "timeout", False, 1, 2.0, ["drain"]),
    (MONITOR_WAKE, "first", DENIED, 0, None, ["monitor_fire"]),
    (MONITOR_WAKE, "continuation", SENT, 1, 2.0, ["drain", "monitor_fire"]),
    (MONITOR_WAKE, "late_reset", SENT, 1, 2.0, ["drain", "monitor_fire"]),
    (MONITOR_WAKE, "third", SENT, 1, 1.0, ["drain", "monitor_fire"]),
    (MONITOR_WAKE, "timeout", SENT, 1, 0.0, ["drain"]),
]


@pytest.mark.parametrize(("wake", "case", "answer", "rows", "credits", "order"), CUTS)
@pytest.mark.asyncio
async def test_a_cut_turn_is_settled_by_whether_a_prompt_ran(
    monkeypatch, caplog, audits, wake, case, answer, rows, credits, order
):
    """The real collector and driver: a refused first prompt, prompt-busy retry and
    continuation, and a real timeout on a continuation, which takes the path main has.

    A refused continuation's row is the plain wake's sum, and for a structured wake the
    stats of the last prompt that ran: 1.0 when a second prompt ran before the refusal."""
    orch, _calls = _wake(monkeypatch)
    monkeypatch.setattr(gw, "stream_and_collect", llm_helpers.stream_and_collect)
    monkeypatch.setattr(llm_helpers, "_PROMPT_BUSY_DELAY", 0)
    monkeypatch.setattr(gw, "build_tool_gate", lambda *_a, **_kw: None)
    usage_row, saved = AsyncMock(), AsyncMock()
    monkeypatch.setattr(gw, "_persist_turn_row", usage_row)
    monkeypatch.setattr(gw, "save_conversation_turn_off_loop", saved)
    orch.conv_log = MagicMock()
    orch._bookkeeping_section = lambda: audits.append({"tool_name": "drain"}) or nullcontext()
    claim = AsyncMock(return_value=True)
    hook = MonitorCompletionHook("loop-1", "fp", AsyncMock(), authorization_callback=claim)
    orch._monitor_completion_hook = lambda loop: hook if wake else None
    sent, ran = [], 2 if case == "third" else 1

    class _Client:
        """Resets its per-turn counters before each prompt, as the session handle does;
        ``late_reset`` resets them after the gate, as the direct client does."""

        last_prompt_stats = AcpPromptStats()

        def _reset(self, late):
            if late is (case == "late_reset"):
                self.last_prompt_stats = self.last_prompt_stats.carry_over()

        async def cancel(self):
            return None

        async def stream(self, message, *, prompt_gate=lambda: None, **_kw):
            self._reset(False)
            if case == "first" or (len(sent) >= ran and case != "timeout"):
                privacy_mode.mark_temporary(THREAD)  # lands before this write
            prompt_gate()
            self._reset(True)
            sent.append(message)
            if case == "busy":
                raise AcpPromptBusy("prompt already in progress")
            if case == "timeout" and len(sent) == 2:
                # The wake's own deadline, reached only once this prompt is written: the
                # loop's clock jumps past it, so the case races no real time.
                loop = asyncio.get_running_loop()
                late = gw._NUDGE_TURN_TIMEOUT + 1
                monkeypatch.setattr(loop, "time", lambda now=loop.time: now() + late)
                await asyncio.Event().wait()
            self.last_prompt_stats.credits = [2.0, 1.0][len(sent) - 1]
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_TOOL_STALL, text=STALL)

    orch.sessions.get_or_create = AsyncMock(return_value=(_Client(), True, False))
    assert await orch._fire_slack_nudge(_loop(THREAD), wake) is answer
    assert len(sent) == {"first": 0, "timeout": 2, "third": 2}.get(case, 1)
    assert usage_row.await_count == rows
    assert credits is None or usage_row.await_args.kwargs["usage"].credits == credits
    assert [a["tool_name"] for a in audits] == order
    assert ("timed out after" in caplog.text) is (case == "timeout")
    orch.slack.post_message.assert_not_awaited()
    saved.assert_not_awaited()


@BOTH_MODES
@pytest.mark.asyncio
async def test_a_plain_loop_update_applies_as_it_did_and_the_wake_still_skips(monkeypatch, mode):
    """``authorize_and_update_nudge`` keeps no mode rule, on a dashboard chat or a thread."""
    privacy_mode.mark(mode, THREAD)
    svc = _Svc(SimpleNamespace(id="loop-1", slot_key=THREAD, message="keep checking", banner=""))
    result = await autonudge_authz.authorize_and_update_nudge(
        svc=svc, loop_id="loop-1", max_cycles=500, source="mcp-directive"
    )
    assert result == (svc.loop, None, 200) and svc.calls[0][1]["max_cycles"] == 500
    orch, calls = _wake(monkeypatch)
    assert await orch._fire_slack_nudge(_loop(THREAD)) is False and calls == []


@pytest.mark.asyncio
async def test_the_default_patrol_on_a_restricted_thread_is_told_no_loop_runs(monkeypatch):
    privacy_mode.mark_temporary(THREAD)
    svc = _Svc()
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    outcome = await conductor_patrol.ensure_patrol(_state(), THREAD)
    assert outcome == (conductor_patrol.REFUSED, conductor_patrol.REASON_CANNOT_HOST)
    note = conductor_patrol.patrol_note(_state(), THREAD, outcome[1])
    assert svc.calls == [] and note.startswith("No patrol runs on your session")
