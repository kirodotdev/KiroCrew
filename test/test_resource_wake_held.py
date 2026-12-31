"""The one question both roads of a resource wake ask: is its subscription still held?"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard.resource_wake_held import subscription_held
from kiro_crew.mcp_gateway import resource_subscriptions

KEY = "dashboard:tab-1"


class Service:
    def __init__(self, *, started: bool = True, unreadable: bool = False, broken: bool = False):
        self.started = started
        self.store_unreadable = unreadable
        self.broken = broken

    def find_subscription(self, session_key: str, sub_id: str) -> Any:
        if self.broken:
            raise RuntimeError("store")
        return (SimpleNamespace(server="files"), "file:///a") if sub_id == "rsub_a" else None

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return False


def _serve(monkeypatch: pytest.MonkeyPatch, service: Any) -> None:
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: service)


def test_no_service_cannot_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, None)
    assert subscription_held(KEY, "rsub_a") is None


def test_a_service_that_cannot_be_read_cannot_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise RuntimeError("gone")

    monkeypatch.setattr(resource_subscriptions, "active_service", broken)
    assert subscription_held(KEY, "rsub_a") is None
    _serve(monkeypatch, Service(broken=True))
    assert subscription_held(KEY, "rsub_a") is None


def test_no_subscription_id_is_not_held(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, Service())
    assert subscription_held(KEY, None) is False
    assert subscription_held(KEY, "") is False


@pytest.mark.parametrize("service", [Service(started=False), Service(unreadable=True)])
def test_a_store_not_loaded_readably_answers_only_without_need_loaded(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    _serve(monkeypatch, service)
    assert subscription_held(KEY, "rsub_a") is None
    # The chat's own queue asks as it always has: the service's records as they are.
    assert subscription_held(KEY, "rsub_a", need_loaded=False) is True
    assert subscription_held(KEY, "rsub_gone", need_loaded=False) is False
