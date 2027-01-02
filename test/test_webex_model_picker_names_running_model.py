"""Webex ``/model`` names and marks the model the live session serves.

``_apply_model`` stores every pick for the next conversation before it knows whether the
live switch lands, and when it cannot land it says so ("this conversation keeps its
current model", "Couldn't switch this conversation"). The next bare ``/model`` then names
and marks the model the session still runs, not the stored pick. Every other kind shows
the stored pick.

Reads the posted header and marked rows; no clock is involved.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from webex_dispatch_helpers import (
    _EMAIL,
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _dispatcher,
    _inbound,
)

from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
from kiro_crew.llm_helpers_parts.model_fallback import TURN_FALLBACK_ATTR

_MODELS = [
    {"modelId": "old-model", "name": "Old Model"},
    {"modelId": "new-model", "name": "New Model"},
]
# The list is Auto, then the advertised rows, so these are the numbers `/model` takes.
_AUTO_ROW, _NEW_ROW = "1", "3"
_OLD = ("**Model** — currently Old Model", ["Old Model"])
_NEW = ("**Model** — currently New Model", ["New Model"])
_AUTO = ("**Model** — currently Auto (let the backend choose)", ["Auto (let the backend choose)"])


class _Client:
    """``session/set_model``: switches the served model, refuses it, or raises."""

    def __init__(self, provider: _Running) -> None:
        self._provider = provider
        self.mode = "accept"

    async def set_model(self, model_id: str) -> None:
        if self.mode == "raise":
            raise RuntimeError("adapter went away")
        if self.mode == "refuse":
            # The shared-runtime handle keeps its old model and records the id.
            self._provider.model_pin_refused = model_id
            return
        self._provider.running = model_id


class _Running(FakeProvider):
    """A live session that reports the model it serves, as ``AcpProvider`` does."""

    def __init__(self) -> None:
        super().__init__([AcpEvent(kind=EVENT_COMPLETE)])
        self.running = "old-model"
        self.model_pin_refused = ""
        self.client = _Client(self)

    def available_models(self) -> list[dict]:
        return list(_MODELS)

    @property
    def served_model(self) -> str:
        return self.running


def _running() -> tuple[Any, FakeSessions, _Running]:
    provider = _Running()
    sessions = FakeSessions(provider)
    return _dispatcher(sessions, FakeCtx(), FakeClient()), sessions, provider


async def _pick(d: Any, sessions: FakeSessions, number: str, *, busy: bool = False) -> str:
    """Send ``/model <number>``, with a reply holding the session's semaphore if *busy*."""
    sessions._acquire = not busy
    await d.handle_message(_inbound(f"/model {number}"))
    sessions._acquire = True
    return d.client.sent[-1][1]


async def _listing(d: Any) -> tuple[str, list[str]]:
    """Send a bare ``/model`` and return its header line and the marked rows' labels."""
    await d.handle_message(_inbound("/model"))
    lines = d.client.sent[-1][1].split("\n")
    marked = [
        line.split(". ", 1)[1].removesuffix(" ·  current")
        for line in lines
        if line.endswith(" ·  current")
    ]
    return lines[0], marked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "busy", "reply"),
    [
        ("accept", True, "but a reply is still running"),
        ("refuse", False, "⚠️ Couldn't switch this conversation to **New Model** —"),
        ("raise", False, "⚠️ Couldn't switch this conversation to **New Model** (RuntimeError)"),
    ],
    ids=["reply-running", "refused", "raised"],
)
async def test_a_pick_the_live_session_did_not_take_is_not_shown_as_current(
    mode: str, busy: bool, reply: str
) -> None:
    d, sessions, provider = _running()
    provider.client.mode = mode
    assert reply in await _pick(d, sessions, _NEW_ROW, busy=busy)

    assert await _listing(d) == _OLD
    assert provider.running == "old-model"
    # The pick still waits for the next conversation.
    assert d._model_pref == {_EMAIL: "new-model"}


_AFTER: dict[str, Callable[[FakeSessions, _Running], None]] = {
    "nothing": lambda sessions, provider: None,
    "no-served-model": lambda sessions, provider: setattr(provider, "running", ""),
    "unadvertised-id": lambda sessions, provider: setattr(
        provider, "running", "profile/arn:old-model"
    ),
    "fallback": lambda sessions, provider: setattr(
        provider, TURN_FALLBACK_ATTR, ("new-model", "old-model")
    ),
    # The account check flagged the session: the next message starts a fresh one.
    "retiring": lambda sessions, provider: setattr(sessions, "retiring", True),
    "no-live-session": lambda sessions, provider: setattr(sessions, "_has_session", False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pick", "busy", "after", "shown"),
    [
        (_NEW_ROW, False, "nothing", _NEW),
        ("", False, "nothing", _AUTO),
        (_AUTO_ROW, False, "nothing", _AUTO),
        (_NEW_ROW, True, "no-served-model", _NEW),
        (_NEW_ROW, True, "unadvertised-id", _NEW),
        (_NEW_ROW, True, "fallback", _NEW),
        (_NEW_ROW, True, "retiring", _NEW),
        (_NEW_ROW, True, "no-live-session", _NEW),
    ],
    ids=[
        "accepted-switch",
        "no-pick",
        "auto-pick",
        "no-served-model",
        "unadvertised-id",
        "fallback",
        "retiring",
        "no-live-session",
    ],
)
async def test_other_kinds_show_the_stored_pick(
    pick: str, busy: bool, after: str, shown: tuple[str, list[str]]
) -> None:
    d, sessions, provider = _running()
    if pick:
        await _pick(d, sessions, pick, busy=busy)
    _AFTER[after](sessions, provider)

    assert await _listing(d) == shown
