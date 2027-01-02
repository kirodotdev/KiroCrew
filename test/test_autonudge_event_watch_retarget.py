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
