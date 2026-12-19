"""Main's own tests for ``test_slots_diff.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import slots_diff
from kiro_crew.dashboard.websocket_hub import SLOT_DIFF_WS_FLAG, SLOT_PATCH_WS_FLAG

_ENVELOPE_SKIP = ("type", "data", "slotsSeq")


class _WS(dict):
    """A socket double: the flag mapping ``api_ws`` writes, plus what it was sent."""

    def __init__(self, *, diff: bool, patch: bool = True) -> None:
        super().__init__({"_is_dashboard_user": True, SLOT_PATCH_WS_FLAG: patch})
        self[SLOT_DIFF_WS_FLAG] = diff
        self.closed = False
        self.sent: list[dict[str, Any]] = []

    # Identity, as for a real socket: the owner set holds sockets.
    __hash__ = object.__hash__

    def __eq__(self, other: object) -> bool:
        return self is other


class _Client:
    """Rebuilds the slot list from the frames one socket received, as the SPA does."""

    def __init__(self) -> None:
        self.seq: int | None = None
        self.rows: list[dict[str, Any]] = []
        self.envelope: dict[str, Any] = {}
        self.resyncs = 0

    def apply(self, frame: dict[str, Any]) -> None:
        if frame["type"] == "slots":
            self.seq = frame.get("slotsSeq")
            self.rows = frame["data"]
            self.envelope = {k: v for k, v in frame.items() if k not in _ENVELOPE_SKIP}
            return
        if frame["type"] != "slots_diff":
            return
        data = frame["data"]
        if self.seq is None or data["base"] != self.seq:
            self.seq = None
            self.resyncs += 1
            return
        removed = set(data["removed"])
        changed = {row["key"]: row for row in data["rows"]}
        rows = []
        for row in self.rows:
            if row["key"] in removed:
                continue
            delta = changed.pop(row["key"], None)
            rows.append(row if delta is None else delta["row"])
        assert not changed, "a delta named a row the client does not hold"
        self.rows = rows
        self.envelope = {**self.envelope, **data["envelope"]}
        self.seq = data["seq"]


@pytest.fixture(name="state")
def _state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers._session_card_chips_snapshot", True
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.state._cached_check_status",
        lambda url: {"ci": "passed", "state": "OPEN"},
    )
    monkeypatch.setattr("kiro_crew.dashboard.state._repo_is_public", lambda url: "public" in url)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_grant", lambda url: None)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_denied", lambda url: None)
    sessions = MagicMock(count=0)
    sessions.get_provider.return_value = None
    state = DashboardState(
        sessions=sessions, crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    monkeypatch.setattr(state, "is_yolo_active", lambda: state._yolo)
    monkeypatch.setattr(state, "_spawn_ws_send", lambda ws, msg: ws.sent.append(json.loads(msg)))
    return state


def _connect(state: DashboardState, ws: _WS, *, owner: bool) -> _WS:
    state._ws_clients.append(ws)  # type: ignore[arg-type]
    if owner:
        state._owner_ws_clients.add(ws)  # type: ignore[arg-type]
    return ws


def _flush(state: DashboardState, sockets: list[_WS]) -> None:
    for ws in sockets:
        ws.sent.clear()
    state._do_slots_broadcast()


def _only_slot_frame(ws: _WS) -> dict[str, Any]:
    frames = [f for f in ws.sent if f["type"] in ("slots", "slots_diff")]
    assert len(frames) == 1, [f["type"] for f in ws.sent]
    return frames[0]


def _text(value: Any) -> str:
    return json.dumps(value)


def _seed(state: DashboardState) -> None:
    a = state.get_or_create_slot("chat-a")
    a.append("user", "open a PR please", "msg")
    a.append("assistant", "opened https://github.com/acme/public/pull/1", "msg")
    b = state.get_or_create_slot("chat-b")
    b.append("user", "which one?", "msg")
    b.append("assistant", "pick https://github.com/acme/private/pull/2", "msg")
    state.get_or_create_slot("chat-c").append("user", "hello", "msg")


def _steady(state: DashboardState) -> _WS:
    _seed(state)
    ws = _connect(state, _WS(diff=True), owner=True)
    _flush(state, [ws])
    assert _only_slot_frame(ws)["type"] == "slots"
    return ws


def _base(keys: list[str], envelope: dict[str, str]) -> slots_diff.DiffBase:
    return slots_diff.DiffBase(
        seq=1, keys=keys, rows={k: _text({"key": k}) for k in keys}, envelope=envelope
    )


def test_delta_full_frame_reasons() -> None:
    env = {"yolo": "false"}
    base = _base(["a", "b", "c"], env)
    texts = [_text({"key": k}) for k in ("a", "b", "c")]
    reordered = [_text({"key": k}) for k in ("b", "a", "c")]
    assert slots_diff._delta(base, ["b", "a", "c"], reordered, env) == "rows_added_or_moved"
    added = texts + [_text({"key": "d"})]
    assert slots_diff._delta(base, ["a", "b", "c", "d"], added, env) == "rows_added_or_moved"
    assert (
        slots_diff._delta(base, ["a", "b", "c"], texts, {**env, "slotsHeldKeys": "[]"})
        == "envelope_keys"
    )
    rows, removed, moved = slots_diff._delta(  # type: ignore[misc]
        base, ["a", "c"], [texts[0], _text({"key": "c", "x": 1})], {"yolo": "true"}
    )
    assert rows == [("c", _text({"key": "c", "x": 1}))]
    assert removed == ["b"] and moved == [("yolo", "true")]
