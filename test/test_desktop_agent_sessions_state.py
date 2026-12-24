"""The desktop agent's report says of a session what the sidebar shows.

The rule: one fixture (``fixtures/session_lanes.json``) for it and the sidebar's own
``inferLane`` and ``crewLaneSets``. What feeds it: a session built through the real slot
projection, so a wait the row carries (a choice at the end of a reply) is caught here.
And how long a slot key can be, which an open must take.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import desktop_agent_sessions as das
from kiro_crew.dashboard import desktop_agent_sessions_state as states

FIXTURES = Path(__file__).parent / "fixtures"
LANES = json.loads((FIXTURES / "session_lanes.json").read_text(encoding="utf-8"))

#: The sidebar's name for each signal.
SIGNALS = {
    "subagentAwaiting": "subagent_awaiting",
    "workflowActive": "workflow_active",
    "goalLoopActive": "goal_loop_active",
    "detailedSubagentsRunning": "subagents_running",
    "crewBusy": "crew_busy",
    "crewOpenWork": "crew_open_work",
    "crewStalled": "crew_stalled",
    "crewPerson": "crew_person",
    "crewApproval": "crew_approval",
}


@pytest.mark.parametrize("case", LANES["rule"], ids=[c["name"] for c in LANES["rule"]])
def test_the_report_and_the_sidebar_put_a_row_in_the_same_state(case) -> None:
    signals = states.Signals(**{SIGNALS[k]: bool(v) for k, v in case["signals"].items()})
    assert states.state_of_row(case["row"], signals) == case["state"]


def test_every_signal_is_one_the_sidebar_reads() -> None:
    assert sorted(SIGNALS.values()) == sorted(f.name for f in fields(states.Signals))


@pytest.mark.parametrize("case", LANES["crews"], ids=[c["name"] for c in LANES["crews"]])
def test_a_crew_adds_the_same_signals_on_both_sides(case, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts" if case["lts"] else "oss")
    got = states.crew_signals(case["rows"], case["now"])
    named = {k: [n for n, f in SIGNALS.items() if getattr(s, f)] for k, s in got.items()}
    assert named == case["expected"]


# ── what feeds the rule ──


@pytest.fixture
def real_state(tmp_path, monkeypatch) -> Any:
    monkeypatch.setattr(das, "shared_stores", lambda: frozenset({""}))
    return _make_state(tmp_path)


def _said(state: Any) -> dict[str, str]:
    return {e.slot: e.state for e in asyncio.run(das.read_roster(state)).entries}


CHOICE = "Two ways to do it.\n\n[OPTIONS: Keep the old page | Use the new page]"


def test_a_session_that_waits_only_for_a_choice_is_waiting(real_state) -> None:
    slot = real_state.get_or_create_slot("pick")
    slot.append("user", "how should I do it", "msg msg-u")
    slot.append("assistant", CHOICE, "msg msg-a")
    done = real_state.get_or_create_slot("done")
    done.append("user", "do it", "msg msg-u")
    done.append("assistant", "Done.", "msg msg-a")

    (row,) = [r for r in real_state.serialize_slots() if r["key"] == "pick"]
    assert row["has_options"] is True
    assert not row["pending_approval"] and not row["needs_input"]
    assert _said(real_state) == {"pick": "waiting", "done": "idle"}


def test_an_old_choice_no_longer_waits(real_state) -> None:
    slot = real_state.get_or_create_slot("old")
    slot.append("user", "how should I do it", "msg msg-u")
    slot.append("assistant", CHOICE, "msg msg-a")
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    for message in slot.messages:
        message["ts"] = old
    assert _said(real_state) == {"old": "idle"}


def test_what_the_dashboard_keeps_outside_the_row_counts(real_state, monkeypatch) -> None:
    from kiro_crew.dashboard import session_activity

    for key in ("loop", "flow", "spawn", "unread", "calm"):
        real_state.get_or_create_slot(key)
    found = {"loop": ("automation",), "flow": ("workflow",), "unread": ("unknown",)}
    monkeypatch.setattr(
        session_activity, "session_activity", lambda state, slot, **_: found.get(slot.key, ())
    )
    rows = {"dashboard:spawn": [{"awaitingSpawnApproval": True}]}
    manager = SimpleNamespace(running_agents_for=lambda key: rows.get(key, []))
    listed = real_state.serialize_slots()
    monkeypatch.setattr(real_state, "subagents", manager, raising=False)

    state_of = states.session_states(real_state, listed)
    assert {r["key"]: state_of(real_state.get_slot(r["key"]), r) for r in listed} == {
        "loop": "running",
        "flow": "running",
        "spawn": "waiting",
        "unread": "running",
        "calm": "idle",
    }


@pytest.mark.parametrize(
    "loop, said",
    [
        ({"active": True}, "running"),  # as the dashboard makes one by default: no limit
        ({"active": False}, "idle"),
        ({"active": True, "monitor": SimpleNamespace(outcome=None)}, "running"),
        ({"active": True, "monitor": SimpleNamespace(outcome="met")}, "idle"),
    ],
)
def test_a_loop_or_watch_with_no_limit_counts_while_it_is_armed(
    real_state, monkeypatch, loop, said
) -> None:
    real_state.get_or_create_slot("loop")
    kept = SimpleNamespace(max_cycles=0, max_runtime_secs=0, **loop)
    service = SimpleNamespace(get_by_slot=lambda key: kept if key == "loop" else None)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
    assert _said(real_state) == {"loop": said}


# ── which keys exist ──


def test_the_fold_makes_exactly_the_keys_the_shell_is_checked_with() -> None:
    from kiro_crew.dashboard.slot_buffers import MAX_SLOT_KEY_CHARS
    from kiro_crew.dashboard.state_parts.slot_directory import _normalize_slot_key
    from kiro_crew.mcp_tools.catalog.desktop_sessions import TARGET_MAX_CHARS

    longest = _normalize_slot_key("a:" * MAX_SLOT_KEY_CHARS)
    assert len(longest) <= MAX_SLOT_KEY_CHARS
    assert len(das.SESSION_PREFIX) + 32 <= TARGET_MAX_CHARS
    entry = das.Entry(longest, "", "idle", "", "", (), identity="f" * 32)
    target = asyncio.run(das.open_target(entry.as_row()["target"], [entry]))
    # ``ROUTE_MAX_CHARS`` of the shell (``open-in-app.js``).
    assert isinstance(target, das.OpenTarget) and len(target.route) <= 512
