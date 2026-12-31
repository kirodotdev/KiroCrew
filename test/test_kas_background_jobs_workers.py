"""KAS background jobs in a dispatched worker's and a conductor's chat.

A worker (``kirocrew-worker``) and a conductor get jobs as a plain dashboard chat does (``kas_background_jobs.chat_kind``).
Pinned here: which kinds of chat get jobs; a worker parked on a running job is not
stale on any surface; closing a worker names the jobs it stops; the gateway-wide wake
cap; a gateway restart while a worker's job runs; a work-ledger wake beside a job's
wake on a conductor; the job rule each one's contract gets; and that with
``agent.agent_started_turns`` off every kind keeps today's settings, prompt and
warm-pool choice byte for byte.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _state as _real_state

from kiro_crew import work_ledger as wl
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import agent_spec, sections
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.session_activity import (
    session_activity_for_key,
    session_known_execution_active,
    session_work_pending,
)

_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}
_PROMPT = (Path(jobs.__file__).parents[1] / "config" / "prompt.md").read_text(encoding="utf-8")
_CONDUCTOR = "kirocrew-conductor"


@pytest.fixture
def conductors(monkeypatch):
    import kiro_crew.crew_mode as crew_mode

    monkeypatch.setattr(crew_mode, "conductor_agents", lambda cfg=None: frozenset({_CONDUCTOR}))


@pytest.fixture(autouse=True)
def _off_windows(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases pin the POSIX rule on every host. Native Windows swaps the same
    rule for its own, which ``test_windows_command_cron_text.py`` covers."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def setting(monkeypatch):
    def _set(on: bool) -> None:
        monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: on)

    return _set


def _start(key: str, agent: str) -> bool:
    runtime = SimpleNamespace(
        _agent_capabilities=_CAPS, _harness=SimpleNamespace(jobs_floor_met=True)
    )
    return asyncio.run(jobs.kas_jobs_on(runtime, key, agent))


# ── which chats get jobs ──


@pytest.mark.parametrize(
    ("key", "agent", "kind"),
    [
        ("dashboard:chat-1", "kirocrew", jobs.CHAT_PLAIN),
        ("dashboard_chat-1", "default", jobs.CHAT_PLAIN),
        ("dashboard:chat-1", "kirocrew-worker", jobs.CHAT_WORKER),
        ("dashboard:chat-1", _CONDUCTOR, jobs.CHAT_CONDUCTOR),
        ("dashboard:member-ada", "kirocrew", jobs.CHAT_BOT),
        ("dashboard:chat-1", "kirocrew-mate-worker", jobs.CHAT_WORKER),
        ("slack:C1:1.2", "kirocrew", jobs.CHAT_CHANNEL),
        ("discord:9", "kirocrew-worker", jobs.CHAT_CHANNEL),
        ("cron:nightly", "kirocrew", jobs.CHAT_CRON),
        ("subagent:abc", "kirocrew", jobs.CHAT_SUBAGENT),
        ("side:chat-1:1", "kirocrew", jobs.CHAT_OTHER),
        ("", "kirocrew", jobs.CHAT_OTHER),
    ],
)
def test_each_kind_of_chat_is_named_and_only_plain_worker_and_conductor_get_jobs(
    conductors, monkeypatch, key, agent, kind
):
    # A Bot's worker, its Bot in Trust.
    monkeypatch.setattr(bt, "_bot_worker_without_trust", lambda key, agent: False)
    monkeypatch.setattr(bt, "worker_chat_left_trust", lambda key, agent: False)
    assert jobs.chat_kind(key, agent) == kind
    gets = kind in {jobs.CHAT_PLAIN, jobs.CHAT_WORKER, jobs.CHAT_CONDUCTOR}
    assert jobs.chat_gets_jobs(key, agent) is gets
    assert bt.chat_gets_jobs(key, agent) is gets
    assert jobs.session_gets_jobs(key, agent, _CAPS) is (gets and jobs.started_turns_on())


def test_a_worker_another_crew_dispatched_here_gets_no_jobs(conductors, setting, monkeypatch):
    """Its crew reads its liveness as the turn only, so it stays as on main (B1d)."""
    from kiro_crew import remote_dispatch_mailbox as mailbox

    setting(True)
    request = mailbox.parse_work_item(
        {
            "conductor_key": "chat-hub-1",
            "item_id": "it_0123abcd",
            "title": "remote item",
            "acceptance": {"kind": "human_approval"},
        }
    )
    mailbox.open_mailbox(request, "chat-r")
    key = "dashboard:chat-r"
    # Whatever agent the other crew picked for it, a worker's or a conductor's.
    for agent in ("kirocrew-worker", "kirocrew-mate-worker", _CONDUCTOR):
        assert jobs.session_gets_jobs(key, agent, _CAPS) is False
        assert bt.chat_gets_jobs(key, agent) is False
        assert bt.jobs_need_cold_start(key, agent) is False
    # A local worker is not affected.
    assert bt.chat_gets_jobs("dashboard:chat-l", "kirocrew-worker") is True
    # A binding read that fails keeps it as on main too.
    monkeypatch.setattr(mailbox, "read_binding", lambda *_a, **_k: (_ for _ in ()).throw(OSError()))
    assert bt.chat_gets_jobs("dashboard:chat-l", "kirocrew-worker") is False
    # So does a binding path the store refuses, without breaking the chat's start.
    refused = wl.WorkLedgerError("outside the bindings directory", code="invalid_value")
    monkeypatch.setattr(mailbox, "read_binding", lambda *_a, **_k: (_ for _ in ()).throw(refused))
    assert bt.chat_gets_jobs("dashboard:chat-l", "kirocrew-worker") is False


def test_all_three_call_sites_admit_a_worker_and_a_conductor(conductors, setting):
    """The session start, the dashboard's job list and the warm-pool choice agree."""
    setting(True)
    for agent in ("kirocrew-worker", _CONDUCTOR):
        assert jobs.session_gets_jobs("dashboard:chat-w", agent, _CAPS) is True
        assert bt.chat_gets_jobs("dashboard:chat-w", agent) is True
        assert bt.jobs_need_cold_start("dashboard:chat-w", agent) is True
        assert _start("dashboard:chat-w", agent) is True
        assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:chat-w") is True


# ── case 1: a worker parked on a running job is not stale ──


def _worker(tmp_path):
    state = _real_state(tmp_path)
    slot = state.get_or_create_slot("chat-worker-1")
    state.subagents = None
    slot.agent = "kirocrew-worker"
    return state, slot


def test_a_worker_parked_on_a_running_job_is_not_stale_on_any_surface(tmp_path):
    state, slot = _worker(tmp_path)
    key = effective_session_key(slot)
    assert jobs.chat_gets_jobs(key, slot.agent) is True
    bt.STORE.upsert("sid-w", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    bt.STORE.bind("sid-w", key, None)
    parked = datetime.now(timezone.utc) - timedelta(seconds=wl.DEFAULT_STALE_WINDOW_SECS * 2)
    item = wl.WorkItem(status="progress", last_report_at=parked.isoformat(timespec="seconds"))

    # The job is bound as ``dashboard:chat-worker-1``; the ledger asks as ``chat-worker-1``.
    for spelling in ("chat-worker-1", "dashboard:chat-worker-1", "dashboard_chat-worker-1"):
        assert bt.STORE.running_for_key(spelling) == 1
    activity = session_activity_for_key(state, "chat-worker-1")
    assert "background_job" in activity
    # The board badge (known execution) and the stall wake (pending work) agree.
    assert session_known_execution_active(activity) is True
    assert session_work_pending(activity) is True
    assert wl.is_stale(item, worker_running=session_work_pending(activity)) is False

    # The job ends: nothing runs, so the same window flags the quiet item again.
    bt.STORE.upsert("sid-w", bt.BACKEND_KAS, "j1", status=bt.STATUS_COMPLETED)
    activity = session_activity_for_key(state, "chat-worker-1")
    assert "background_job" not in activity
    assert wl.is_stale(item, worker_running=session_work_pending(activity)) is True


def test_another_sessions_job_does_not_keep_a_worker_alive(tmp_path):
    state, _slot = _worker(tmp_path)
    bt.STORE.upsert("sid-x", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    bt.STORE.bind("sid-x", "dashboard:chat-worker-10", None)
    assert "background_job" not in session_activity_for_key(state, "chat-worker-1")


# ── case 4: closing a worker names the jobs it stops ──


def test_closing_a_worker_with_a_running_job_names_the_jobs_it_stops(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state
    from session_control_helpers import _key, _peer_target, _slot

    from kiro_crew.dashboard import session_control as sc

    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    bt.STORE.upsert(
        "sid-2",
        bt.BACKEND_KAS,
        "j",
        status=bt.STATUS_RUNNING,
        started_at="2026-01-01T00:00:00+00:00",
    )
    bt.STORE.bind("sid-2", effective_session_key(target), None)
    result = asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))
    assert result == {"ok": True, "target": target.key, "background_jobs_running": 1}
    # The session is torn down, which is what makes KAS stop the job (``session_close``).
    state.sessions.remove.assert_awaited()


def test_the_close_tool_tells_the_conductor_how_many_jobs_stopped():
    from kiro_crew import mcp_dashboard_session_runs as runs

    def _ctx(resp):
        client = MagicMock()
        client.post = MagicMock(return_value=resp)
        return SimpleNamespace(client=client, caller_key="chat-c")

    stopped = runs._run_session_close(
        {"target": "chat-w"}, _ctx({"ok": True, "target": "chat-w", "background_jobs_running": 2})
    )
    assert "It had 2 background job(s) running when its tab closed" in stopped
    # A tab reopened on the same session keeps its jobs: the receipt claims no stop.
    assert "stops them" not in stopped and "does not confirm that they stopped" in stopped
    plain = runs._run_session_close({"target": "chat-w"}, _ctx({"ok": True, "target": "chat-w"}))
    assert "background job" not in plain


def test_a_crew_close_names_the_jobs_the_crews_close_stopped(tmp_path, monkeypatch):
    import json

    from kiro_crew import mcp_session_crew
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew_routes

    # The crew's own DELETE counts the slot's running jobs at its point of no return.
    slot = SimpleNamespace(key="chat-2", _dashboard_card_identity="", _app="")
    state = SimpleNamespace(_slots={"chat-2": slot})
    bt.STORE.upsert(
        "sid-2",
        bt.BACKEND_KAS,
        "j",
        status=bt.STATUS_RUNNING,
        started_at="2026-01-01T00:00:00+00:00",
    )
    bt.STORE.bind("sid-2", effective_session_key(slot), None)

    async def _close(_state, _slot, name, *, pre_pop_check=None):
        if pre_pop_check is not None:
            pre_pop_check()
        state._slots.pop(name, None)

    monkeypatch.setattr(chat_handlers, "close_slot", _close)
    request = SimpleNamespace(
        app={"state": state}, match_info={"slot": "chat-2"}, query={}, get=lambda k, d="": d
    )
    response = asyncio.run(chat_handlers.api_chat_slot_delete(request))
    body = json.loads(response.body.decode("utf-8"))
    assert body == {"ok": True, "background_jobs_running": 1}

    # The hub forwards that count, and the crew close tool says it.
    async def _peer(*_a, **_k):
        return 200, body

    monkeypatch.setattr(crew_routes, "peer_call", _peer)
    monkeypatch.setattr(crew_routes, "_forget_locked", AsyncMock())
    result = asyncio.run(crew_routes._close(SimpleNamespace(), None, "c", "lab", "chat-2"))
    assert result["background_jobs_running"] == 1
    # A retired binding's slot closes the same way, and its receipt keeps the count.
    from kiro_crew.dashboard.handlers import remote_ingest

    monkeypatch.setattr(remote_ingest, "holds_retired_slot", AsyncMock(return_value=True))
    monkeypatch.setattr(remote_ingest, "mark_destroyed", AsyncMock(return_value=True))
    retired = asyncio.run(crew_routes._close(SimpleNamespace(), None, "c", "lab", "chat-2", "b"))
    assert retired["destroyed"] is True and retired["background_jobs_running"] == 1
    client = MagicMock()
    client.post = MagicMock(return_value={**result, "crew_name": "lab"})
    out = mcp_session_crew.run_crew_close(
        {"crew": "lab", "target": "chat-2"}, SimpleNamespace(client=client, caller_key="chat-c")
    )
    assert "It had 1 background job(s) running when its tab closed" in out


# ── case 7: ten workers, the gateway caps ──


class _State:
    def __init__(self, keys) -> None:
        self._slots = {k: SimpleNamespace(key=k) for k in keys}
        self.frames: list[tuple[str, dict]] = []
        self._background_tasks: set = set()

    def broadcast_ws(self, kind: str, payload: dict) -> None:
        self.frames.append((kind, payload))


def test_ten_workers_reach_the_gateway_wake_cap_before_their_own(monkeypatch, conductors):
    keys = [f"chat-w{n}" for n in range(10)]
    assert all(jobs.chat_gets_jobs(f"dashboard:{k}", "kirocrew-worker") for k in keys)
    state = _State(keys)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, k, text, _meta=None: notices.append((k, text))
    )
    per_chat = dash_bt.GATEWAY_WAKE_CAP // len(keys)
    assert per_chat < dash_bt.WAKE_CAP
    allowed = [dash_bt.wake_allowed(state, k) for _ in range(per_chat) for k in keys]
    assert allowed == [True] * dash_bt.GATEWAY_WAKE_CAP
    # The next wake in any chat is past the gateway's cap, not that chat's own.
    assert dash_bt.wake_allowed(state, "chat-w0") is False
    [(where, text)] = notices
    assert where == "chat-w0" and f"{dash_bt.GATEWAY_WAKE_CAP} turns" in text
    assert "across all chats" in text
    assert dash_bt.wake_paused_until(state, "chat-w0") is not None
    # Said once: a paused chat's next wakes are stopped quietly.
    assert dash_bt.wake_allowed(state, "chat-w0") is False
    assert len(notices) == 1


def test_a_gateway_pause_past_a_thread_overshoot_ends_once_the_window_is_under_the_cap(
    monkeypatch, manual_clock
):
    manual_clock.install(monkeypatch, dash_bt)
    monkeypatch.setattr(dash_bt, "_notice", lambda *_a: None)
    keys = [f"chat-w{n}" for n in range(10)]
    state = _State([*keys, "chat-x"])
    assert dash_bt.GATEWAY_WAKE_CAP // len(keys) < dash_bt.WAKE_CAP
    for n in range(dash_bt.GATEWAY_WAKE_CAP):
        assert dash_bt.wake_allowed(state, keys[n % len(keys)]) is True
        manual_clock.advance(10)
    # A thread's admitted wake counts with no second check: one past the cap.
    dash_bt.count_thread_wake(state, "slack:1700000000.000100")
    reg = dash_bt._registry(state)
    assert len(reg["gateway_wakes"]) == dash_bt.GATEWAY_WAKE_CAP + 1
    assert dash_bt.wake_allowed(state, "chat-x") is False
    ends = reg["paused_until"]["chat-x"][0]
    manual_clock.advance(ends - manual_clock.monotonic() + 1)
    # The announced end is when the window is under the cap, not when its oldest left.
    assert dash_bt.wake_allowed(state, "chat-x") is True


def test_sixty_jobs_run_with_none_stopped(monkeypatch, conductors):
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, sid, task, reason, _n: stopped.append(sid) or True
    )
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(_State([])))
    for n in range(60):
        sid = f"sid-w{n % 10}"
        bt.STORE.bind(sid, f"dashboard:chat-w{n % 10}", None)
        bt.STORE.upsert(sid, bt.BACKEND_KAS, f"j{n}", status=bt.STATUS_RUNNING)
    assert stopped == []
    assert sum(len(bt.STORE.running(f"sid-w{n}")) for n in range(10)) == 60


# ── case 8: a gateway restart while a worker's job runs ──


def test_a_restart_ends_a_workers_job_says_so_and_lets_the_item_go_stale(tmp_path, monkeypatch):
    state, slot = _worker(tmp_path)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, k, text, _meta=None: notices.append((k, text))
    )
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, slot, "sid-w")
    bt.STORE.upsert("sid-w", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    assert "background_job" in session_activity_for_key(state, "chat-worker-1")

    assert dash_bt.gateway_stopping(state) == 1
    [row] = bt.STORE.tasks("sid-w")
    assert row.status == bt.STATUS_OUTCOME_UNKNOWN
    assert notices and notices[0][0] == slot.key and "Run again" in notices[0][1]
    # Nothing runs any more, so the worker's quiet item is flagged after the window.
    activity = session_activity_for_key(state, "chat-worker-1")
    assert "background_job" not in activity
    parked = datetime.now(timezone.utc) - timedelta(seconds=wl.DEFAULT_STALE_WINDOW_SECS * 2)
    item = wl.WorkItem(status="progress", last_report_at=parked.isoformat(timespec="seconds"))
    assert wl.is_stale(item, worker_running=session_work_pending(activity)) is True


# ── case 6: a work-ledger wake beside a job's wake on the conductor ──


@pytest.mark.asyncio
async def test_a_ledger_wake_during_a_job_wake_turn_waits_then_runs(conductors):
    from test_autonudge_dashboard_fire import _fake_spawn, _loop, _orchestrator
    from test_autonudge_dashboard_fire import _slot as _nudge_slot

    from kiro_crew.slack import gateway as gw

    assert jobs.chat_gets_jobs("dashboard:chat-c", _CONDUCTOR) is True
    orch = _orchestrator()
    loop = _loop("chat-c")
    state = _State(["chat-c"])
    # The conductor's slot runs the turn its job's end started: that wake is counted.
    assert dash_bt.wake_allowed(state, "chat-c") is True
    spawn = _fake_spawn()
    with (
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
    ):
        orch.dashboard_state.get_slot = MagicMock(return_value=_nudge_slot("chat-c", running=True))
        # Not dropped: the loop stays, and the wake is owed for the turn's end.
        assert await orch._fire_dashboard_nudge(loop) is False
        orch.autonudge_svc.remove.assert_not_awaited()
        assert spawn.calls == []
        # The wake turn ended: the ledger wake runs next.
        orch.dashboard_state.get_slot = MagicMock(return_value=_nudge_slot("chat-c"))
        await orch._fire_dashboard_nudge(loop)
    assert len(spawn.calls) == 1
    # A ledger wake spends none of the job wakes' budget.
    assert len(dash_bt._registry(state)["wakes"]["chat-c"]) == 1


# ── the job rule in each one's contract ──


def _render(agent: str, key: str, label: str | None = PROVIDER_LABEL_KAS) -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        key,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
        background_jobs=lambda: agent_spec._live_background_jobs(label, key),
    )


def _today(agent: str, key: str) -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        key,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
    )


def _with_job_texts(text: str, agent: str) -> str:
    rule = sections.JOBS_RUNTIME_PROCESS_RULE
    if agent == _CONDUCTOR:
        rule = sections.JOBS_CONDUCTOR_PROCESS_RULE
    return text.replace(sections.RUNTIME_PROCESS_RULE, rule).replace(
        sections.WAIT_UNTIL_PID_SENTENCE, sections.JOBS_WAIT_SENTENCE
    )


@pytest.mark.parametrize(
    ("agent", "rule"),
    [
        ("kirocrew-worker", sections.JOBS_WORKER_RULE),
        (_CONDUCTOR, sections.JOBS_CONDUCTOR_RULE),
    ],
)
def test_a_worker_and_a_conductor_with_jobs_are_told_how_a_job_meets_their_reports(
    conductors, setting, agent, rule
):
    setting(True)
    assert _start("dashboard:chat-r", agent) is True
    after = _render(agent, "dashboard:chat-r")
    assert after.count(rule) == 1
    # Only the job texts and the rule move.
    today = _today(agent, "dashboard:chat-r")
    assert after.replace(f"\n\n{rule}", "", 1) == _with_job_texts(today, agent)
    other = (set([sections.JOBS_WORKER_RULE, sections.JOBS_CONDUCTOR_RULE]) - {rule}).pop()
    assert other not in after


def test_a_conductor_with_no_prompt_of_its_own_still_gets_the_rule(conductors, setting):
    setting(True)
    assert _start("dashboard:chat-e", _CONDUCTOR) is True
    rendered = agent_spec._render_contract(
        _CONDUCTOR,
        "",
        "dashboard:chat-e",
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
        background_jobs=lambda: agent_spec._live_background_jobs(
            PROVIDER_LABEL_KAS, "dashboard:chat-e"
        ),
    )
    assert sections.JOBS_CONDUCTOR_RULE in rendered


def test_a_conductor_is_not_sent_to_a_call_its_spec_does_not_approve(conductors, setting):
    """Its spec approves ``schedule`` in advance and not its shell, so a pause that is a job
    would put an approval card in a patrol nobody watches."""
    from kiro_crew.agent_parts import spec_grants

    for grants in (
        spec_grants._CONDUCTOR_CORE_GRANTS,
        spec_grants._PIPELINE_CONDUCTOR_CORE_GRANTS,
    ):
        assert {f"@kirocrew-core/{v}" for v in ("schedule", "list", "cancel")} <= set(grants)
    rule = sections.JOBS_CONDUCTOR_PROCESS_RULE
    assert "your own `schedule`: for a check at a time the user set, a pause of any" in rule
    assert "sleep 180" not in rule and "A pause is a job" not in rule
    setting(True)
    assert _start("dashboard:chat-e", _CONDUCTOR) is True
    assert rule in _render(_CONDUCTOR, "dashboard:chat-e")
    # A worker's spec approves the whole server.
    assert _start("dashboard:chat-w", "kirocrew-worker") is True
    assert sections.JOBS_RUNTIME_PROCESS_RULE in _render("kirocrew-worker", "dashboard:chat-w")


def test_a_plain_chat_with_jobs_gets_no_role_rule(setting):
    setting(True)
    assert _start("dashboard:chat-p", "kirocrew") is True
    after = _render("kirocrew", "dashboard:chat-p")
    assert sections.JOBS_WORKER_RULE not in after and sections.JOBS_CONDUCTOR_RULE not in after


def test_the_worker_rule_says_what_the_ledger_does():
    rule = sections.JOBS_WORKER_RULE
    assert "`progress`" in rule and "not flagged stale" in rule
    assert "Never report `done` while a job you started still runs" in rule
    assert "a new turn usually starts" in rule
    # The wake cap can stop that turn; both rules say what happens then.
    assert "goes stale" in rule and "goes stale" in sections.JOBS_CONDUCTOR_RULE


# ── case 14: agent-started turns off, every kind is today's, byte for byte ──


_EVERY_KIND = [
    ("dashboard:chat-1", "kirocrew"),
    ("dashboard:chat-1", "kirocrew-worker"),
    ("dashboard:chat-1", _CONDUCTOR),
    ("dashboard:member-ada", "kirocrew"),
    ("dashboard:chat-1", "kirocrew-mate-worker"),
    ("dashboard:chat-1", "kirocrew-mate-conductor"),
    ("slack:C1:1.2", "kirocrew"),
    ("cron:nightly", "kirocrew"),
    ("subagent:abc", "kirocrew"),
]


@pytest.mark.parametrize(("key", "agent"), _EVERY_KIND)
def test_started_turns_off_every_kind_keeps_todays_settings_prompt_and_pool(
    conductors, setting, key, agent
):
    setting(False)
    assert jobs.chat_kind(key, agent) in {
        jobs.CHAT_PLAIN,
        jobs.CHAT_WORKER,
        jobs.CHAT_CONDUCTOR,
        jobs.CHAT_BOT,
        jobs.CHAT_CHANNEL,
        jobs.CHAT_CRON,
        jobs.CHAT_SUBAGENT,
    }
    # The setting the session start states, and the warm-pool choice.
    assert jobs.session_gets_jobs(key, agent, _CAPS) is False
    assert _start(key, agent) is False
    assert bt.jobs_need_cold_start(key, agent) is False
    # The contract, byte for byte.
    assert _render(agent, key) == _today(agent, key)
