"""``DashboardState.attach_services``: the gateway's services, given to a state that has chats."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from restore_window_helpers import A, B, next_start, saved_home, write_chat

from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history
from kiro_crew.dashboard.state import DashboardState, SessionsToCome
from kiro_crew.session_surface import has_dashboard_surface

SERVICES = ("sessions", "crons", "lessons", "subagents", "context_builder", "consolidator")
SERVICES += ("task_runner", "slack_client")


def _services() -> dict[str, MagicMock]:
    found = {name: MagicMock(name=name) for name in SERVICES}
    found["sessions"].get_slack_link.return_value = (None, None)
    return found


def _state(**services) -> DashboardState:
    given = {"sessions": SessionsToCome(), "crons": None, "lessons": None, **services}
    return DashboardState(start_time=0.0, **given)  # type: ignore[arg-type]


@pytest.mark.parametrize("later", [False, True])
def test_a_state_is_wired_the_same_whenever_it_gets_them(monkeypatch, later) -> None:
    from kiro_crew.dashboard.handlers import _shared

    for name in ("require_live_session_memory_mode", "resolve_session_memory_mode"):
        monkeypatch.setattr(_shared, name, lambda state, key, _of=name: (_of, state, key))
    services = _services()
    if later:
        state = _state()
        state.attach_services(**services)
    else:
        state = _state(**services)
    assert {name: getattr(state, name) for name in SERVICES} == services
    assert services["sessions"].keepalive_route_served is True
    asked = services["subagents"]._memory_mode_for_session("k")
    assert asked == ("require_live_session_memory_mode", state, "k")
    asked = services["context_builder"].memory_mode_for_session("k")
    assert asked == ("resolve_session_memory_mode", state, "k")
    assert services["context_builder"].dashboard_state is state
    # No chat is open, so nobody is told of one.
    services["sessions"].set_active_dashboard_slots.assert_not_called()


def test_the_chats_built_before_them_are_told_and_get_their_slack_thread(
    tmp_path, monkeypatch
) -> None:
    home = saved_home(tmp_path, monkeypatch)
    state = next_start(home)
    state.sessions = SessionsToCome()  # type: ignore[assignment]
    for key in (A, B):
        with owed_tabs.building(state, key):
            state.get_or_create_slot(key)
    assert not state._slots[A]._slack_linked
    services = _services()
    links = {f"dashboard:{A}": ("1700000000.000100", "C123")}
    services["sessions"].get_slack_link.side_effect = lambda key: links.get(key, (None, None))
    state.attach_services(**services)
    services["sessions"].set_active_dashboard_slots.assert_called_once_with(
        {f"dashboard:{A}", f"dashboard:{B}"}
    )
    assert has_dashboard_surface(f"dashboard:{A}")
    assert state._slots[A]._slack_linked and not state._slots[B]._slack_linked
    # A reply in that thread finds its chat.
    assert state._slack_to_slot == {"1700000000.000100": A}


def test_a_chats_own_compaction_threshold_reaches_the_manager(tmp_path, monkeypatch) -> None:
    home = saved_home(tmp_path, monkeypatch)
    write_chat(home, A, autocompact_pct=71.0)
    state = next_start(home)
    state.sessions = SessionsToCome()  # type: ignore[assignment]
    for key in (A, B):
        with owed_tabs.building(state, key):
            assert _rehydrate_slot_from_history(state, key) is not None
    services = _services()
    state.attach_services(**services)
    services["sessions"].set_autocompact_pct.assert_called_once_with(f"dashboard:{A}", 71.0)


def test_the_manager_to_come_answers_for_no_session_and_invents_nothing() -> None:
    none = SessionsToCome()
    assert none.get_provider("k") is None and none.session_keys() == []
    assert none.get_slack_link("k") == (None, None)
    with pytest.raises(AttributeError):
        none.get_or_create  # type: ignore[attr-defined]
