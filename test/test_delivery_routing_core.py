"""The ``delivery`` part of routing.core: one path and one loop check for unattended wakes."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import routing_boot, routing_core
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard import goal_reminder, mate_welcome, session_deliver


def _set_mode(monkeypatch, core: str, fallback: tuple[str, ...] = ()) -> None:
    routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


class _Query:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def drives(self, session_key: str) -> bool:
        self.asked.append(session_key)
        return self.answer


def test_a_gateway_prompt_row_is_the_inject_row_it_always_was() -> None:
    assert session_deliver.origin_row(session_deliver.gateway_prompt("heartbeat_prompt")) == (
        "inject",
        "msg msg-inject",
        {"injectKind": "heartbeat"},
    )
    with pytest.raises(ValueError):
        session_deliver.origin_row(session_deliver.gateway_prompt("nope"))


def test_the_loop_check_asks_the_query_port_and_reads_a_failure_as_no_loop() -> None:
    query = _Query(True)
    assert session_deliver.loop_drives("dashboard_bot", query) is True
    assert query.asked == ["dashboard_bot"]

    class Broken:
        def drives(self, session_key: str) -> bool:
            raise RuntimeError("service gone")

    assert session_deliver.loop_drives("dashboard_bot", Broken()) is False


@pytest.mark.parametrize(("core", "fallback"), [("on", ()), ("on", ("watches",))])
def test_with_delivery_on_the_heartbeat_asks_the_port(monkeypatch, core, fallback) -> None:
    _set_mode(monkeypatch, core, fallback)
    query = _Query(True)
    monkeypatch.setattr(routing_boot, "loop_drives_query", lambda: query)
    with patch("kiro_crew.ledger_wake.worker_loop_will_fire") as direct:
        assert goal_reminder._monitor_loop_drives("dashboard_bot") is True
    direct.assert_not_called()
    assert query.asked == ["dashboard_bot"]


@pytest.mark.parametrize(("core", "fallback"), [("off", ()), ("shadow", ()), ("on", ("delivery",))])
def test_with_delivery_off_the_heartbeat_asks_the_work_ledger_as_today(
    monkeypatch, core, fallback
) -> None:
    _set_mode(monkeypatch, core, fallback)
    monkeypatch.setattr(routing_boot, "loop_drives_query", lambda: pytest.fail("port asked"))
    with patch("kiro_crew.ledger_wake.worker_loop_will_fire", return_value=False) as direct:
        assert goal_reminder._monitor_loop_drives("dashboard_bot") is False
    direct.assert_called_once()


def test_a_hidden_turn_starts_through_the_one_starter_with_its_flags_as_given() -> None:
    sentinel = object()
    state, slot = MagicMock(), MagicMock()
    with patch.object(mate_welcome, "dispatch_hidden_turn", return_value=sentinel) as start:
        got = session_deliver.deliver_hidden(state, slot, "check in", human_seen=False)
    assert got is sentinel
    start.assert_called_once_with(state, slot, "check in", human_seen=False)


def test_a_channel_nudge_asks_its_session_whether_it_is_busy() -> None:
    sessions = MagicMock()
    sessions.is_busy.return_value = True
    assert session_deliver.channel_session_busy(sessions, "slack:C1") is True
    sessions.is_busy.assert_called_once_with("slack:C1")
    assert session_deliver.channel_session_busy(None, "slack:C1") is False
