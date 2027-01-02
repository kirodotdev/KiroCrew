"""The loop reads say "starting" while the service is on but not loaded yet.

The gateway answers HTTP before ``AutoNudgeService.start`` publishes the service.
Without this field that answer equals the one an install with the service turned
off gets, and the dashboard took it for "nothing is armed".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew.dashboard.handlers import autonudge as h


def _body(response: Any) -> dict:
    return json.loads(response.body.decode("utf-8"))


def _request(slot: str = "chat-1") -> Any:
    return SimpleNamespace(match_info={"slot_key": slot}, remote="test", app={}, headers={})


@pytest.fixture
def no_service(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(h, "_autonudge_get", lambda: None)
    monkeypatch.setattr(h, "_require_monitor_owner", AsyncMock(return_value=None))
    return monkeypatch


READS = [
    (h.api_autonudge_list, {"enabled": False, "loops": []}),
    (h.api_autonudge_get, {"enabled": False, "loop": None}),
    (h.api_monitors_list, {"enabled": False, "monitors": []}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "off_answer"), READS)
async def test_service_on_but_not_loaded_says_starting(
    no_service: pytest.MonkeyPatch, route: Any, off_answer: dict
) -> None:
    no_service.setenv("KIROCREW_AUTONUDGE", "1")
    assert _body(await route(_request())) == {**off_answer, "starting": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "off_answer"), READS)
async def test_service_turned_off_answers_as_before(
    no_service: pytest.MonkeyPatch, route: Any, off_answer: dict
) -> None:
    no_service.setenv("KIROCREW_AUTONUDGE", "0")
    assert _body(await route(_request())) == off_answer


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["1", "0"])
async def test_monitor_slot_read_adds_starting_only_while_loading(
    no_service: pytest.MonkeyPatch, flag: str
) -> None:
    no_service.setenv("KIROCREW_AUTONUDGE", flag)
    payload = _body(await h.api_monitor_slot_get(_request()))
    assert payload["enabled"] is False and payload["monitor"] is None
    assert ("starting" in payload) is (flag == "1")


@pytest.mark.asyncio
async def test_loaded_service_never_says_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = SimpleNamespace(get_by_slot=lambda _slot: None, list_all=lambda: [])
    monkeypatch.setattr(h, "_autonudge_get", lambda: svc)
    monkeypatch.setattr(h, "_require_monitor_owner", AsyncMock(return_value=None))
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    for route in (
        h.api_autonudge_list,
        h.api_autonudge_get,
        h.api_monitors_list,
        h.api_monitor_slot_get,
    ):
        assert "starting" not in _body(await route(_request()))
