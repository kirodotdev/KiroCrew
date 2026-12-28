"""A turn the owner types into a scheduled job's tab is judged as the dashboard (#61406).

The job's tab runs its turns on the job's own key (``cron:<job_id>``), which
classifies to the ``cron`` surface. Only the mark the dashboard's authenticated
send path sets (``_turn_owner_sent``) moves such a turn onto the ``dashboard``
profile; the job's run, a report turn, its sub-agents, a per-run key, an
unattended context, a forged or teammate mark and an unreadable state all keep
the ``cron`` profile.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import cron_turn_agents, session_surface
from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.cron_tab_owner_turn import owner_turn_holds
from kiro_crew.hooks import unattended_turn
from kiro_crew.platform import governance_profiles as gp

SCOPE = "capabilities.script_hooks"
JOB_KEY = "cron:job-7"
TAB = "cron-job-7"


def _write(d, name, body):
    (d / f"{name}.json").write_text(json.dumps(body))


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    _write(
        d,
        "cron-tight",
        {
            "name": "cron-tight",
            "bind": {"type": "surface", "id": "cron"},
            "tools": {"mode": "allow", "allow": ["read"]},
        },
    )
    _write(
        d,
        "dash",
        {
            "name": "dash",
            "bind": {"type": "surface", "id": "dashboard"},
            "tools": {"mode": "allow", "allow": ["read", "shell"]},
        },
    )
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


def _tab(**marks):
    fields = {
        "key": TAB,
        "linked_session_key": JOB_KEY,
        "running": True,
        "_turn_user_sent": True,
        "_turn_owner_sent": True,
        "_turn_teammate_sent": False,
        "_turn_channel_origin": False,
        "_turn_channel_narrowed": False,
        "_turn_contributors": (),
    }
    fields.update(marks)
    return SimpleNamespace(**fields)


@pytest.fixture
def tab(monkeypatch):
    """The job's open tab, with the owner's typed turn running in it."""
    slot = _tab()
    state = SimpleNamespace(get_slot=lambda name: slot if name == TAB else None)
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({JOB_KEY}))
    monkeypatch.setattr(deny_override, "live_dashboard_state", lambda state_=None: state)
    return slot


def _name(key):
    prof = gp.resolve_active_scope(key)
    return prof.name if prof is not None else None


def test_owner_typed_turn_in_cron_tab_resolves_the_dashboard_profile(profiles, tab):
    assert owner_turn_holds(JOB_KEY) is True
    assert _name(JOB_KEY) == "dash"


def test_hook_command_the_cron_profile_refuses_is_judged_as_a_dashboard_turn(profiles, tab):
    """The reported symptom: a ``script_hooks`` ``commands`` list on the cron profile
    refused a global hook in the person's turn, and with it every tool call."""
    _write(
        profiles,
        "cron-tight",
        {
            "name": "cron-tight",
            "bind": {"type": "surface", "id": "cron"},
            "capabilities": {
                "script_hooks": {
                    "enabled": True,
                    "scopes": {"commands": {"mode": "allow", "allow": ["exit 0"]}},
                }
            },
        },
    )
    item = "commands:/opt/probe hook"

    def permitted(key):
        return getattr(gp.governance_permits(SCOPE, item, session_key=key), "permitted", None)

    assert permitted("dashboard:chat-1") is True
    assert permitted(JOB_KEY) is True
    tab.running = False
    assert permitted(JOB_KEY) is False


def test_no_running_turn_keeps_cron(profiles, tab):
    tab.running = False
    assert _name(JOB_KEY) == "cron-tight"


def test_scheduled_run_keeps_cron_while_it_holds_the_key(profiles, tab):
    def mode():
        return ""

    run_mode.begin(JOB_KEY, mode)
    try:
        assert _name(JOB_KEY) == "cron-tight"
    finally:
        run_mode.end(JOB_KEY, mode)
    assert _name(JOB_KEY) == "dash"


def test_unattended_context_keeps_cron(profiles, tab):
    with unattended_turn(True):
        assert _name(JOB_KEY) == "cron-tight"


def test_report_turn_keeps_cron(profiles, tab):
    with cron_turn_agents.report_turn_note(TAB, JOB_KEY, ""):
        assert _name(JOB_KEY) == "cron-tight"


def test_subagent_and_per_run_keys_keep_their_own_surface(profiles, tab):
    # A sub-agent the job (or the tab's turn) started is judged on its own key.
    _write(
        profiles,
        "sub",
        {"name": "sub", "bind": {"type": "surface", "id": "subagent"}, "tools": {"mode": "allow"}},
    )
    assert _name("subagent:abc") == "sub"
    # A run's own key is not the tab's key.
    assert _name("cron:job-7:run-1") == "cron-tight"


@pytest.mark.parametrize(
    "marks",
    [
        {"_turn_owner_sent": False},
        {"_turn_owner_sent": 1},
        {"_turn_owner_sent": "true"},
        {"_turn_owner_sent": False, "_turn_teammate_sent": True},
        {"_turn_teammate_sent": True},
        {"_turn_channel_origin": True},
        {"_turn_channel_narrowed": True},
        {"linked_session_key": "cron:job-8"},
    ],
)
def test_forged_or_foreign_marks_keep_cron(profiles, tab, marks):
    for name, value in marks.items():
        setattr(tab, name, value)
    assert _name(JOB_KEY) == "cron-tight"


def test_unreadable_state_keeps_cron(profiles, monkeypatch):
    def boom(_name):
        raise RuntimeError("no state")

    state = SimpleNamespace(get_slot=boom)
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({JOB_KEY}))
    monkeypatch.setattr(deny_override, "live_dashboard_state", lambda state_=None: state)
    assert _name(JOB_KEY) == "cron-tight"


def test_no_tab_keeps_cron(profiles, monkeypatch):
    monkeypatch.setattr(deny_override, "live_dashboard_state", lambda state_=None: None)
    assert _name(JOB_KEY) == "cron-tight"
