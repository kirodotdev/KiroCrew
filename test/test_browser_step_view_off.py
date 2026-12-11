"""A browser step with the live view turned off (``browser.live.enabled: false``).

Pinned: ``js``, ``cdp``, ``http_get`` and ``upload`` still ask the person. The
chat's event carries only the step, marked ``view_off``, so the chat draws the
same step panel alone, with no picture; Allow once and Trust (where offered) run
the call, Deny runs nothing, and the event after it settles takes the panel away.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import step_approval as sa
from kiro_crew.dashboard.handlers import browser_ops as mod
from kiro_crew.dashboard.handlers import browser_step_ask as steps

pytestmark = pytest.mark.asyncio

_SESSION = "dashboard:chat-1"
_KEY = bht.browser_session_key(_SESSION)
_PAGE = "https://app.example/form"
_ARGS: dict[str, dict[str, Any]] = {
    "js": {"expression": "document.title"},
    "cdp": {"method": "Page.reload"},
    "http_get": {"url": "https://app.example/"},
    "upload": {"ref": "e4", "path": ""},
}
#: Where Trust is offered: an upload, and a ``js`` in the current tab.
_TRUSTED_OPS = ("js", "upload")


@pytest.fixture(autouse=True)
def _quiet(tmp_path: Any, _floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(steps, "_audit", lambda *_a, **_k: None)
    _floor_monkeypatch.setattr(bht, "_pending", {})

    async def _no_dns(_url: str) -> None:
        return None  # No name is resolved: no network beyond loopback.

    _floor_monkeypatch.setattr(mod, "check_listed_host", _no_dns)
    # The card expands an upload's entries as the op would, so the file is real.
    home = tmp_path / "home"
    home.mkdir()
    (home / "a.pdf").write_bytes(b"pdf")
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))
    _floor_monkeypatch.setitem(_ARGS["upload"], "path", str(home / "a.pdf"))
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


class _ViewOff(_State):
    """A person's chat with one dashboard window open and the live view turned off."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []
        hub = hub_mod.get_live_hub()
        hub._config = SimpleNamespace(enabled=False)
        # With the view off no stream ever gave the card a state.
        hub._session(_KEY).state = ""

    async def _publish(self, _event: str, data: Any) -> int:
        self.events.append(data)
        return self.windows


async def _call(
    monkeypatch: pytest.MonkeyPatch, state: _State, op: str, approval: str = ""
) -> tuple[dict[str, Any], list[str]]:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": _PAGE, "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    ran: list[str] = []

    async def _op(name: str, *_a: Any, **_k: Any) -> dict[str, Any]:
        ran.append(name)
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    hub_mod.get_live_hub()._session(_KEY).url = _PAGE
    answer, _ = await mod.run_browser_op(
        _SESSION, op, dict(_ARGS[op]), state=state, approval=approval
    )
    return answer, ran


@pytest.mark.parametrize(
    ("op", "action"),
    [
        (op, action)
        for op in _ARGS
        for action in (sa.ACTION_ALLOW, sa.ACTION_TRUST, sa.ACTION_DENY)
        if action != sa.ACTION_TRUST or op in _TRUSTED_OPS
    ],
)
async def test_with_the_view_off_the_step_still_asks_on_its_panel_alone(
    monkeypatch: pytest.MonkeyPatch, op: str, action: str
) -> None:
    state = _ViewOff()
    first, ran = await _call(monkeypatch, state, op)
    assert first["code"] == "needs_approval" and ran == []
    # The chat is sent the step alone, marked so it draws no picture.
    shown = state.events[-1]
    assert shown["view_off"] is True and shown["approval"]["id"] == first["ask_id"]
    assert ("trust_host" in shown["approval"]) is (op in _TRUSTED_OPS)
    step = steps.find(_SESSION, first["ask_id"])
    assert step is not None
    assert steps.answer(_KEY, step, action) == ""
    await asyncio.sleep(0)  # The settle's publication is scheduled on the loop.
    # The event after it settles takes the panel away.
    assert state.events[-1]["view_off"] is True and state.events[-1]["approval"] is None
    after, ran = await _call(monkeypatch, state, op, approval=first["ask_id"])
    if action == sa.ACTION_DENY:
        assert after["ok"] is False and ran == []
    else:
        assert after.get("ok") is True and ran == [op]
    granted = state._slots["chat-1"]._trusted_patterns
    assert bool(granted) is (action == sa.ACTION_TRUST)


async def test_with_the_view_off_nothing_but_a_waiting_step_is_sent() -> None:
    state = _ViewOff()
    hub = hub_mod.get_live_hub()
    hub._session(_KEY).state = "live"
    assert await hub.ask_changed(_KEY) == 0 and state.events == []


async def test_a_reconnecting_window_does_not_stop_the_event_that_takes_the_panel_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _ViewOff()
    first, _ran = await _call(monkeypatch, state, "cdp")
    hub = hub_mod.get_live_hub()
    step = steps.find(_SESSION, first["ask_id"])
    assert step is not None
    step.settle(sa.DENIED)
    # Another window reconnects and reads its snapshot before the broadcast goes out.
    assert hub.snapshot_events()[0]["approval"] is None
    await asyncio.sleep(0)  # The settle's publication is scheduled on the loop.
    assert state.events[-1]["view_off"] is True and state.events[-1]["approval"] is None
