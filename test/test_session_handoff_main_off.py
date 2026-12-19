"""Main's own tests for ``test_session_handoff.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- autouse fixtures apply by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_managers


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


#: Spelled out rather than read from the production set, so a change to it fails here.
WIDENED = (
    "send",
    "read",
    "summary",
    "queue",
    "run_queued",
    "stop",
    "close",
    "adopt",
    "release",
    "handoff",
)
#: Verbs that stay with the creator after a handoff.
CREATOR_ONLY = ("fork", "rename", "set_model")


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    _floor_monkeypatch.setattr(sc, "manager_chain_enabled", lambda: False)
    asyncio.run(sc.refresh_manager_chain())
    session_managers.reset_cache()
    yield
    session_managers.reset_cache()


def _team(state):
    """A person's tab, a lead it started, and a conductor and worker the lead opened.

    The lead is agent-created, so it is fenced: the caller class the fence is about.
    """
    owner = _slot(state, "chat-owner")
    lead = _slot(state, "chat-lead")
    conductor = _slot(state, "chat-conductor")
    worker = _slot(state, "chat-worker")
    lead._created_by = owner.key
    conductor._created_by = lead.key
    worker._created_by = lead.key
    return lead, conductor, worker


def _chain_on(monkeypatch) -> None:
    """Turn the chain switch on and publish it, as the off-loop prewarm does."""
    monkeypatch.setattr(sc, "manager_chain_enabled", lambda: True)
    asyncio.run(sc.refresh_manager_chain())


def _reaches(state, caller, target, operation: str) -> bool:
    try:
        sc.authorize_target(
            state, caller_session_key=_key(caller), target=target.key, operation=operation
        )
    except sc.SessionControlError as exc:
        assert exc.code == "not_creator", exc.code
        return False
    return True


def _hand(state, caller, target, to):
    return asyncio.run(
        sc.handoff_target(state, caller_session_key=_key(caller), target=target.key, to=to.key)
    )


def _notices(slot) -> list[str]:
    return [m["content"] for m in slot.messages if m.get("role") == "notice"]


# ── nothing handed over ──────────────────────────────────────────────────────


# ── a handoff moves control ─────────────────────────────────────────────────


def test_a_handoff_moves_the_target_under_the_new_manager_in_the_tree(tmp_path, monkeypatch):
    from kiro_crew.crew_log import emit

    state = _make_state(tmp_path)
    lead, conductor, worker = _team(state)
    edges: list[dict] = []

    def _adopted(sid, *, on_settled, **kwargs):
        edges.append({"sid": sid, **kwargs})
        on_settled(True)

    async def _sid(_state, key):
        return f"sid-{key}"

    monkeypatch.setattr(emit, "enabled", lambda: True)
    monkeypatch.setattr(emit, "on_session_adopted", _adopted)
    monkeypatch.setattr(sc, "_live_sid_of", lambda _state, key: f"sid-{key}")
    monkeypatch.setattr(sc, "_slot_tree_parent", lambda key: (True, lead.key, {}))
    monkeypatch.setattr(sc, "_recorded_sid_of", _sid)

    result = _hand(state, lead, worker, conductor)

    assert result["tree_moved"] is True
    assert edges == [
        {
            "sid": f"sid-{worker.key}",
            "slot": worker.key,
            "parent_slot": conductor.key,
            "parent_sid": f"sid-{conductor.key}",
            "previous_parent_slot": lead.key,
            "previous_parent_sid": f"sid-{lead.key}",
        }
    ]


# ── who may hand over, and to whom ──────────────────────────────────────────


# ── the record survives a restart, and a bad one fails closed ───────────────


# ── the manager chain switch ────────────────────────────────────────────────


# ── the per-caller slot cap ─────────────────────────────────────────────────


# ── handoffs are serialized ─────────────────────────────────────────────────
