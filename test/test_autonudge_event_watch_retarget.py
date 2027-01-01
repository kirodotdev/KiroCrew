"""An edit never moves a gated watch on MCP events to another pull request.

The row polls the pull request it was armed on, so a new message or judge brief that
aims at another one, at none the arm could resolve, or at a session is refused in words,
and nothing in the row changes, the other fields of the same edit included. The arm's
own resolver judges it (``infer_subject``, ``names_a_session``), the message and the
brief together. A message that names no pull request, or the same one in another
spelling, is taken. Each path that edits a gated row is covered: the popover's PATCH
(message and caps; it takes no brief), a Resume that carries a message, and the
``monitor_update`` tool (message and brief); the bridge's ``update`` they all reach takes
a brief alone or with a message. No restart arms a gated row again.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_quiet_loops as quiet
from aiohttp.test_utils import TestClient, TestServer
from test_autonudge_routes_event_watch import _app, quiet_sel  # noqa: F401
from test_events_watch_turn_limits import GATED_PR, SLOT, _gated_defaults, _World  # noqa: F401

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import event_bridge
from kiro_crew.dashboard.handlers import autonudge as handler
from kiro_crew.dashboard.session_directive_apply import apply_session_directive

key, home = quiet.key, quiet.home
OTHER = "https://github.com/acme/widgets/pull/43"


async def _setup(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, *, brief_only: bool = False
) -> tuple[_World, AutoNudgeService, str, Any]:
    world = _World(tmp / "events")
    gated = await world.arm_gated(max_cycles=5)
    if brief_only:
        # Armed as a brief names its subject: the message names no pull request.
        state = world.row(gated)["state"]
        loop = {**state["loop"], "message": "Keep it green.", "judge": {"targets": [GATED_PR]}}
        world.source._events.set_state(gated, {**state, "loop": loop})
    svc = AutoNudgeService(base_dir=tmp / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
    bridge = await event_bridge.bind(svc, world.source)
    assert bridge is not None
    bridge._find = lambda: world.source
    return world, svc, gated, bridge


def _unchanged(world: _World, gated: str, before: dict[str, Any]) -> None:
    assert world.row(gated)["state"] == before, "nothing in the row changed"
    assert world.row(gated)["source"]["arguments"]["url"] == GATED_PR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("patch", "says"),
    [
        pytest.param(
            {"message": f"Drive {OTHER} to green.", "max_cycles": 9},
            "acme/widgets#43",
            id="another-pr",
        ),
        pytest.param(
            {"message": "Drive it to green and read chat-123-456 too."},
            "names a session",
            id="a-session",
        ),
        pytest.param(
            {"message": f"Drive {GATED_PR} and {OTHER} to green."}, "no single", id="two-prs"
        ),
        pytest.param(
            {"active": True, "message": f"Drive {OTHER} to green."},
            "acme/widgets#43",
            id="resume-with-message",
        ),
    ],
)
async def test_the_popover_edit_that_aims_elsewhere_is_refused_and_changes_nothing(
    key: None,
    home: Path,
    quiet_sel: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    patch: dict[str, Any],
    says: str,
) -> None:
    world, svc, gated, bridge = await _setup(home, monkeypatch)
    if patch.get("active") is True:
        await bridge.update(gated, {"active": False})  # Paused: a Resume carries the edit.
    before = world.row(gated)["state"]
    client = TestClient(TestServer(_app(MagicMock(running=False))))
    await client.start_server()
    try:
        resp = await client.patch(f"/api/autonudge/{gated}", json=patch)
        text = await resp.text()
        assert 400 <= resp.status < 500, text
        assert says in text and GATED_PR in text and "arm a new one" in text
        _unchanged(world, gated, before)
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "brief_only"),
    [
        pytest.param("Keep it green, no pull request named.", False, id="names-none"),
        pytest.param(f"Drive {GATED_PR}/files to green.", False, id="same-pr-other-spelling"),
        pytest.param(f"Drive {GATED_PR}, blocked on #7.", False, id="own-pr-and-a-blocker"),
        pytest.param("Keep it green again.", True, id="brief-keeps-its-pr"),
    ],
)
async def test_an_edit_that_keeps_the_pull_request_is_taken(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, message: str, brief_only: bool
) -> None:
    world, svc, gated, bridge = await _setup(home, monkeypatch, brief_only=brief_only)
    try:
        view = await bridge.update(gated, {"message": message})
        assert view is not None and world.loop(gated).message == message
        assert world.row(gated)["source"]["arguments"]["url"] == GATED_PR
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("both", [False, True], ids=["brief-only", "message-and-brief"])
async def test_a_brief_that_moves_the_subject_is_refused(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, both: bool
) -> None:
    """Armed from the brief's one target: a brief naming another one would be the
    subject, alone or with a message that names it too."""
    world, svc, gated, bridge = await _setup(home, monkeypatch, brief_only=True)
    patch: dict[str, Any] = {"judge": {"targets": [OTHER]}}
    if both:
        patch["message"] = f"Drive {OTHER} to green."
    before = world.row(gated)["state"]
    try:
        with pytest.raises(ValueError, match="acme/widgets#43"):
            await bridge.update(gated, patch)
        _unchanged(world, gated, before)
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("patch", "says"),
    [
        pytest.param({"message": f"Drive {OTHER} to green."}, "acme/widgets#43", id="another-pr"),
        pytest.param(
            {"message": "Drive it to green and read chat-123-456 too."},
            "names a session",
            id="a-session",
        ),
        pytest.param(
            {"judge": {"wake_when": "red", "targets": ["chat-123-456"]}},
            "names a session",
            id="brief-session",
        ),
    ],
)
async def test_the_tool_edit_that_aims_elsewhere_is_refused_and_changes_nothing(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, patch: dict[str, Any], says: str
) -> None:
    world, svc, gated, _bridge = await _setup(home, monkeypatch)
    before = world.row(gated)["state"]
    try:
        said = await apply_session_directive(
            object(),
            SimpleNamespace(key=SLOT, _app=""),
            f"dashboard:{SLOT}",
            "monitor_update",
            {"patch": patch},
        )
        assert says in said and GATED_PR in said and "arm a new one" in said, said
        _unchanged(world, gated, before)
    finally:
        svc.stop()


# -- a watch armed under channel_servers.watches_on_events ------------------------------


async def _switch_setup(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, *, brief_only: bool = False
) -> tuple[_World, AutoNudgeService, str, Any]:
    """As :func:`_setup`, the row armed under the switch: it may go back to today's engine,
    which finds its pull request only in the message or the brief."""
    world, svc, gated, bridge = await _setup(tmp, monkeypatch, brief_only=brief_only)
    state = world.row(gated)["state"]
    world.source._events.set_state(gated, {**state, "under_switch": True, "chat_mode": True})
    bridge._rows[gated] = world.row(gated)
    return world, svc, gated, bridge


@pytest.mark.asyncio
async def test_a_switch_watch_edit_that_names_no_pull_request_is_refused_in_the_popover(
    key: None,
    home: Path,
    quiet_sel: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Today's engine takes the same edit and then wakes on every interval without reading
    the pull request; a switch watch keeps its link instead, and says which one it is."""
    world, svc, gated, _bridge = await _switch_setup(home, monkeypatch)
    before = world.row(gated)["state"]
    client = TestClient(TestServer(_app(MagicMock(running=False))))
    await client.start_server()
    try:
        resp = await client.patch(
            f"/api/autonudge/{gated}", json={"message": "Keep it green, no pull request named."}
        )
        text = await resp.text()
        assert 400 <= resp.status < 500, text
        assert "Your edit was not saved: this goal follows " + GATED_PR in text
        assert "Put that link back in the message or the judge brief, then save." in text
        body = json.loads(text)
        assert (body["code"], body["url"]) == ("watch_link_kept", GATED_PR), "coded for the popover"
        _unchanged(world, gated, before)
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        pytest.param({"max_cycles": 9}, id="limits"),
        pytest.param({"idle_secs": 900}, id="interval"),
        pytest.param({"active": False}, id="pause"),
    ],
)
async def test_a_switch_watch_edit_that_touches_neither_string_is_never_refused(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, patch: dict[str, Any]
) -> None:
    world, svc, gated, bridge = await _switch_setup(home, monkeypatch)
    state = world.row(gated)["state"]
    loop = {**state["loop"], "message": "Keep it green."}  # Its link already gone.
    world.source._events.set_state(gated, {**state, "loop": loop})
    bridge._rows[gated] = world.row(gated)
    try:
        assert await bridge.update(gated, dict(patch)) is not None
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "brief_only"),
    [
        pytest.param(f"Drive {GATED_PR} to green, then tell me.", False, id="keeps-its-link"),
        pytest.param("Keep it green again.", True, id="brief-keeps-its-pr"),
        pytest.param("Drive PR #42 to green.", False, id="bare-number"),
    ],
)
async def test_a_switch_watch_edit_that_keeps_its_pull_request_goes_back_on_it(
    key: None,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    brief_only: bool,
) -> None:
    """Taken, then the switch is off at the next start: today's engine reads the same pull
    request from the loop's own strings (``loop_subject``), as its tick does."""
    from kiro_crew.autonudge_service import event_way_back
    from kiro_crew.autonudge_service.subject import loop_subject
    from kiro_crew.dashboard import resource_event_sink, watches_on_events

    monkeypatch.setattr(
        "kiro_crew.autonudge_service.subject.read_session_texts",
        lambda *_a, **_k: [f"Watching {GATED_PR} for you."],
    )
    world, svc, gated, bridge = await _switch_setup(home, monkeypatch, brief_only=brief_only)
    try:
        assert await bridge.update(gated, {"message": message}) is not None
    finally:
        svc.stop()
    monkeypatch.setattr(
        resource_event_sink, "store_path", lambda _home: world.tmp_path / "events.db"
    )
    monkeypatch.setattr(
        watches_on_events, "_facts", watches_on_events._Facts(switch=False, events_path=False)
    )
    again = AutoNudgeService(base_dir=home / "back")
    try:
        assert await event_way_back.before_arm(again, home) == 1
        moved = again._loops[gated]
        assert moved.message == message
        found = loop_subject(moved)
        assert found is not None and found.subject == moved.monitor.target
        assert GATED_PR.endswith(found.subject.rsplit("#", 1)[-1])
    finally:
        again.stop()
