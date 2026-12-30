"""The desktop agent at the chokepoint: the hold, the pointer rule and the screenshot switch.

The real dispatcher runs over the shipped fake backend. A desktop session is a session
key the installed slot-origin lookup names as ``desktop_agent``; the hold is one on
injected fakes, so nothing reads the real input clock. The screenshot spool is moved
into the test's own directory, so "no file written" is read off a directory nothing
else writes to.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _client,
    _reset_ctx,
    home_fixture,
    mock_sel_fixture,
    no_agent_spec_rewrite,
    no_real_probe,
    profiles_dir_fixture,
)
from computer_use_desktop_agent_helpers import (  # noqa: F401 -- fixtures are requested by name
    CHILD,
    CHILD_B,
    DESK,
    DESK_B,
    FILES,
    LOST,
    ON_NO_CONTROL,
    ON_SAVE,
    OTHER,
    PRESS,
    Clock,
    Idle,
    Person,
    _as_a_mac,
    _calls,
    _get_state,
    _read_and_run,
    _shows,
    clock_fixture,
    fake_fixture,
    held_fixture,
    idle_fixture,
    keystone_fixture,
    person_fixture,
)

from kiro_crew import mcp_computer
from kiro_crew.computer_use import card_control, commit_rule, desktop_agent, enable_state, gate
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_MOUSE_MOVED,
    CG_EVENT_SCROLL_WHEEL,
    HANDS_QUIET_SECS,
    POINT_OLD,
    REFUSAL_NOT_RUNNING,
    REFUSAL_PAUSED,
    REFUSAL_PERSON_ACTIVE,
    REFUSAL_PERSON_THERE,
    REFUSAL_POINT_OLD,
    REFUSAL_POINTER_BUSY,
    REFUSAL_STOPPED,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    OBS_SCREENSHOT,
    OBS_SUPPRESSED_DESKTOP_NOTE,
    OBS_SUPPRESSED_NOTE,
    OBS_UNCHECKED_DESKTOP_NOTE,
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    ComputerUseError,
    DriverResult,
    ListRows,
)
from kiro_crew.computer_use.what_changed import READ_ALL
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel_api
from kiro_crew.dashboard.handlers.computer_use import KeystoneFieldRefused, keystone_patch
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_WINDOW_BOUNDS,
    FakeNode,
)

PAYLOAD_SCREENSHOT = gate.PAYLOAD_SCREENSHOT
DRAW = {"app": "Fake Draw"}
#: The owner turned the desktop agent's screenshots off.
OFF = {STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}


# ── the tool surface ──


def test_the_tool_list_is_still_the_eleven_tools() -> None:
    assert [tool["name"] for tool in mcp_computer._tool_definitions()] == [
        "computer_list_apps",
        "computer_launch_app",
        "computer_get_state",
        "computer_click",
        "computer_drag",
        "computer_type_text",
        "computer_press_key",
        "computer_set_value",
        "computer_scroll",
        "computer_perform_action",
        "computer_end_turn",
    ]


# ── the screenshot switch ──


def test_with_the_switch_off_a_desktop_session_gets_no_image_and_no_file(
    fake, held, keystone
) -> None:
    keystone(**OFF)
    text = _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is False
    assert OBS_SUPPRESSED_DESKTOP_NOTE in text
    assert list(fake.shots.iterdir()) == []
    assert ".jpeg" not in text


def test_another_session_still_gets_its_screenshot(fake, held) -> None:
    text = _get_state(OTHER)
    assert _calls(fake, "snapshot")[-1]["want_image"] is True
    files = list(fake.shots.iterdir())
    assert len(files) == 1
    assert str(files[0]) in text
    assert OBS_SUPPRESSED_DESKTOP_NOTE not in text


@pytest.mark.parametrize(
    ("leaf", "on_a_mac", "passed", "note"),
    [
        ({}, False, (), ""),
        # macOS can ask at the first capture: only the person's own Run check may cause that.
        ({}, True, (), OBS_UNCHECKED_DESKTOP_NOTE),
        ({}, True, (False,), OBS_UNCHECKED_DESKTOP_NOTE),
        ({}, True, (True,), ""),
        # Run again with no window open: what macOS had to ask is asked.
        ({}, True, (True, False), ""),
        ({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}, True, (), ""),
        (OFF, True, (True,), OBS_SUPPRESSED_DESKTOP_NOTE),
    ],
)
def test_a_switch_nobody_touched_waits_for_the_run_check_on_a_mac(
    fake, held, keystone, home: Path, monkeypatch, leaf, on_a_mac, passed, note
) -> None:
    from kiro_crew.computer_use import check_record, desktop_session

    identity_here = (("host", "desktop"), ("macos", "26"))
    monkeypatch.setattr("kiro_crew.platform_compat.IS_MACOS", on_a_mac)
    monkeypatch.setattr(desktop_session, "macos_check_identity", lambda: identity_here)
    for outcome in passed:
        # An update asks nothing again, so a check of an older version counts.
        check_record.record(
            check_record.leaf_dir(home), identity_here, "0.1", passed=outcome, detail="", at=1.0
        )
    keystone(**leaf)
    text = _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is not bool(note)
    assert len(list(fake.shots.iterdir())) == (0 if note else 1)
    notes = {OBS_SUPPRESSED_DESKTOP_NOTE, OBS_UNCHECKED_DESKTOP_NOTE}
    assert {said for said in notes if said in text} == ({note} if note else set())
    # The request itself says so too, for an agent that asks for no picture.
    said = {
        "": panel_api.SCREEN_SCREENSHOTS_ON,
        OBS_UNCHECKED_DESKTOP_NOTE: panel_api.SCREEN_NOT_CHECKED,
        OBS_SUPPRESSED_DESKTOP_NOTE: panel_api.SCREEN_TEXT_ONLY,
    }
    assert panel_api.read_facts().screen == said[note]


def test_a_switch_turned_off_during_the_question_permits_no_picture(
    held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Untouched waits for the check and off is off, so no mix of the two reads as on."""
    from kiro_crew.computer_use import setup

    reads = iter([({}, None), (OFF, None)])
    monkeypatch.setattr("kiro_crew.platform_compat.IS_MACOS", True)
    monkeypatch.setattr(setup, "macos_check_passed", lambda: False)
    monkeypatch.setattr(enable_state, "load_state_for_report", lambda: next(reads))
    assert desktop_agent.screenshots_withheld(DESK, attested=True) is True


@pytest.mark.parametrize("value", [False, "true", 1, "yes", None, [True]])
def test_any_other_value_than_true_keeps_the_switch_off(fake, held, keystone, value: Any) -> None:
    keystone(**{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: value})
    assert enable_state.desktop_agent_screenshots() is False
    _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is False
    assert list(fake.shots.iterdir()) == []


def test_the_leaf_reads_off_from_an_unreadable_keystone(home: Path) -> None:
    (home / "computer_use.json").write_text("{not json", encoding="utf-8")
    assert enable_state.desktop_agent_screenshots() is False


def test_the_channels_drop_only_the_screenshot_for_a_desktop_session(fake, held, keystone) -> None:
    keystone(**OFF)
    desk = gate.permitted_observation_channels(session_key=DESK)
    other = gate.permitted_observation_channels(session_key=OTHER)
    assert OBS_SCREENSHOT not in desk
    assert other - desk == {OBS_SCREENSHOT}
    assert gate.withheld_screenshot_note(session_key=DESK) == OBS_SUPPRESSED_DESKTOP_NOTE
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_NOTE


def test_the_ceiling_reads_whether_the_running_call_was_attested(fake, held, keystone) -> None:
    """While a desktop turn is live an unattested call is a desktop caller's."""
    keystone(**OFF)
    held.start_run(DESK)
    assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)
    with desktop_agent.calling(OTHER, attested=False):
        assert OBS_SCREENSHOT not in gate.permitted_observation_channels(session_key=OTHER)
        assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_DESKTOP_NOTE
    with desktop_agent.calling(OTHER, attested=True):
        assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)
    held.turn_ended(DESK)
    with desktop_agent.calling(OTHER, attested=False):
        assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)


def test_a_dispatch_that_names_no_attestation_has_no_root(fake, held) -> None:
    """A caller that cannot attest its key (the CLI, an app backend) passes nothing."""
    _get_state(DESK)
    held.start_run(DESK)
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK)
    assert REFUSAL_NOT_RUNNING in text
    assert _calls(fake, "click") == []


def test_a_check_that_cannot_be_made_withholds_the_screenshot(monkeypatch) -> None:
    def broken(_session_key: str, *, attested: bool) -> bool:
        raise RuntimeError("keystone unreadable")

    monkeypatch.setattr(desktop_agent, "screenshots_withheld", broken)
    assert OBS_SCREENSHOT not in gate.permitted_observation_channels(session_key=OTHER)
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_DESKTOP_NOTE


def test_the_ceiling_drops_an_image_that_reached_a_desktop_reply(fake, held, keystone) -> None:
    keystone(**OFF)
    payload = {PAYLOAD_SCREENSHOT: "/tmp/shot.jpeg", "tree": "kept", "screenshot_bytes": 9}
    dropped = gate.apply_observation_ceiling(payload, session_key=DESK)
    assert not dropped.get(PAYLOAD_SCREENSHOT)
    assert not dropped.get("screenshot_bytes")
    assert dropped["tree"] == "kept"
    assert payload[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"
    kept = gate.apply_observation_ceiling(payload, session_key=OTHER)
    assert kept[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"


def test_a_launch_refresh_takes_no_image_for_a_desktop_session(fake, held, keystone) -> None:
    keystone(**OFF)
    held.start_run(DESK)
    out = tools.dispatch_tool(
        "computer_launch_app", {"app": "Fake Draw"}, session_key=DESK, attested=True
    )
    assert _calls(fake, "launch_app"), out
    snaps = _calls(fake, "snapshot")
    assert snaps and all(call["want_image"] is False for call in snaps), out
    assert list(fake.shots.iterdir()) == []


@pytest.mark.asyncio
async def test_the_invoke_leg_opens_no_frame_scope_for_a_desktop_session(
    home, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import screencast

    keystone(**OFF)
    seen: dict[str, Any] = {}

    def _fake_dispatch(tool_name, args, *, session_key, agent="", app="", **_kw):
        seen[session_key] = screencast.active_scope()
        return "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", _fake_dispatch)
    async with _client(attest_declared_key=True) as client:
        for key in (DESK, OTHER):
            await client.post(
                "/api/computer-use/invoke",
                json={"tool": "computer_get_state", "args": FILES, "session_key": key},
                headers={"X-Session-Key": key},
            )
    assert seen[DESK] is None
    assert seen[OTHER] is not None and seen[OTHER].session_key == OTHER


# ── the hold at the chokepoint ──


@pytest.mark.parametrize("move, refusal", [("stop", REFUSAL_STOPPED), ("pause", REFUSAL_PAUSED)])
def test_a_stopped_or_paused_run_refuses_the_desktop_sessions_clicks(
    fake, held, move: str, refusal: str
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    getattr(held, move)()
    text = tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    assert refusal in text
    assert _calls(fake, "click") == []
    # Reads still answer, and another session is untouched.
    assert "Fake Files" in _get_state(DESK)
    _get_state(OTHER)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=OTHER, attested=True
    )
    assert len(_calls(fake, "click")) == 1


def test_a_desktop_sessions_click_names_the_target(fake, held) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


def test_the_person_moving_the_mouse_refuses_only_a_pointer_moving_click(
    fake, held, idle: Idle
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_MOUSE_MOVED] = 0.2
    text = tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=DESK,
        attested=True,
    )
    assert REFUSAL_PERSON_ACTIVE in text
    assert _calls(fake, "click") == []
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    assert len(_calls(fake, "click")) == 1
    _get_state(OTHER)
    tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=OTHER,
        attested=True,
    )
    assert len(_calls(fake, "click")) == 2


def test_a_pointer_click_waits_for_a_second_of_quiet(fake, held, idle: Idle) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_MOUSE_MOVED] = 1.5
    tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=DESK,
        attested=True,
    )
    assert len(_calls(fake, "click")) == 1


KEYS = ("computer_type_text", {**FILES, "element_index": 4, "text": "hi"}, "type_text")


@pytest.mark.parametrize("event_type", [CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN])
@pytest.mark.parametrize("tool, args, method", [KEYS, PRESS])
def test_a_verb_waits_while_the_person_works_in_its_window(
    fake, held, idle: Idle, clock: Clock, tool: str, args: Any, method: str, event_type: int
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[event_type] = 0.1
    began = clock.now
    out = tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert len(_calls(fake, method)) == 1, out
    assert clock.now - began >= HANDS_QUIET_SECS - 0.1
    assert held.snapshot().state == RUN_RUNNING
    # Another chat's call is none of the desktop agent's.
    idle.by_type[event_type] = 0.0
    began = clock.now
    _get_state(OTHER)
    tools.dispatch_tool(tool, args, session_key=OTHER, attested=True)
    assert clock.now == began


@pytest.mark.parametrize(
    "call, waits",
    [
        (PRESS, False),
        (KEYS, True),
        # A menu takes the keys, whatever window it opens in.
        (("computer_click", {**PRESS[1], "mouse_button": "right"}, "click"), True),
        # A click in a field gives it the focus, and a text that is set in it does not.
        (("computer_click", {**FILES, "element_index": 6}, "click"), True),
        (("computer_set_value", {**FILES, "element_index": 6, "value": "hi"}, "set_value"), False),
        (
            (
                "computer_perform_action",
                {**FILES, "element_index": 4, "action": "AXShowMenu"},
                "perform_action",
            ),
            True,
        ),
        # So does a window that comes up over the one they type in.
        (
            (
                "computer_perform_action",
                {**FILES, "element_index": 1, "action": "AXRaise"},
                "perform_action",
            ),
            True,
        ),
    ],
)
def test_in_another_window_only_a_verb_that_takes_the_keys_waits(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch, call: Any, waits: bool
) -> None:
    tool, args, method = call
    monkeypatch.setattr(fake, "keys_elsewhere", lambda _app: True)
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    began = clock.now
    tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert len(_calls(fake, method)) == 1
    assert (clock.now > began) is waits


@pytest.mark.parametrize(
    "role, waits", [("AXPopUpButton", True), ("AXTextArea", True), ("AXButton", False)]
)
def test_in_another_window_a_press_of_a_label_waits_as_one_of_what_it_is_in(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch, role: str, waits: bool
) -> None:
    """The label takes no press, so the driver goes on to what is around it."""
    around = FakeNode(role=role, children=(FakeNode(role="AXStaticText", value="Options"),))
    window = FakeNode(role="AXWindow", title="Options", children=(around,))
    fake.stage_tree(FAKE_FILES_APP.key, window)
    monkeypatch.setattr(fake, "keys_elsewhere", lambda _app: True)
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    began = clock.now
    tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1
    assert (clock.now > began) is waits


def test_a_person_who_starts_after_the_wait_is_found_right_before_the_act(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def types_meanwhile(*_args: Any, **_kwargs: Any) -> Any:
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "type_text", types_meanwhile)
    text = tools.dispatch_tool(KEYS[0], KEYS[1], session_key=DESK, attested=True)
    assert REFUSAL_PERSON_THERE in text
    assert held.snapshot().state == RUN_RUNNING


def test_a_scroll_while_the_driver_checks_the_window_refuses_the_point(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)
    clock.now = time.monotonic() + 10  # the snapshot's own clock

    def scrolled(*_args: Any, **_kwargs: Any) -> Any:
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = 0.0
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", scrolled)
    click = {**FILES, "x": 300, "y": 200, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert REFUSAL_POINT_OLD in out, out


@pytest.mark.parametrize(
    ("method", "lasts", "why"),
    [
        ("global", 0.1, REFUSAL_PERSON_ACTIVE),
        ("global", 2.0, REFUSAL_POINT_OLD),
        ("app_post", 0.1, REFUSAL_POINT_OLD),
        ("sky_click", 0.1, REFUSAL_POINT_OLD),
    ],
)
def test_a_scroll_during_the_last_look_at_the_screen_keeps_the_click_back(
    fake,
    held,
    idle: Idle,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    lasts: float,
    why: str,
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def scrolled(*_args: Any, **_kwargs: Any) -> Any:
        clock.now = time.monotonic()  # the call's own clock
        served_call.check()
        # While it is asked whose pixel that is, which can take longer than the pointer rule
        # looks back.
        clock.now = time.monotonic() + 0.1 + lasts
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = lasts
        served_call.check_over()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", scrolled)
    out = _click(click_method=method)
    assert why in out, out
    assert held.snapshot().sky_clicked == frozenset(), "kept back is not tried"


def test_a_key_during_the_last_read_of_the_field_keeps_the_write_back(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def typed(*_args: Any, **_kwargs: Any) -> Any:
        clock.now = time.monotonic()  # the call's own clock
        served_call.check()
        served_call.check_over()
        clock.now = time.monotonic() + 1
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
        served_call.check_over()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "set_value", typed)
    write = {**FILES, "element_index": 4, "value": "hi"}
    out = tools.dispatch_tool("computer_set_value", write, session_key=DESK, attested=True)
    assert REFUSAL_PERSON_THERE in out, out


def test_a_stop_while_the_app_says_whether_it_is_in_front_keeps_the_click_back(
    fake, held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow answer is asked for before the last look at the run, not after it."""
    from kiro_crew.computer_use import served_call

    monkeypatch.setattr(fake, "frontmost", lambda _app: True)
    _get_state(DESK)
    held.start_run(DESK)

    def answers_late(_app: Any) -> bool:
        held.stop()
        return True

    def click(*_args: Any, **_kwargs: Any) -> Any:
        monkeypatch.setattr(fake, "frontmost", answers_late)
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", click)
    out = _click(click_method="global")
    assert REFUSAL_STOPPED in out, out


@pytest.mark.parametrize("last", ["check", "check_over"])
@pytest.mark.parametrize("method", ["global", "app_post", "sky_click"])
def test_a_yes_at_a_point_is_for_its_reading_until_the_click_goes_out(
    fake, held, monkeypatch: pytest.MonkeyPatch, method: str, last: str
) -> None:
    """Another call of the chat reads the window while the driver waits for its turn, or looks
    whose pixel that is. The person allowed what they saw in the reading before."""
    from kiro_crew.computer_use import served_call
    from kiro_crew.computer_use.backend import run_guarded

    _get_state(DESK)
    held.start_run(DESK)
    index = cu_service.get_shared_service().index
    allowed = card_control.in_window(index.held(FAKE_FILES_APP.window_key, session_key=DESK))

    def read_meanwhile() -> Any:
        served_call.check()
        served_call.check_over()
        _get_state(DESK)
        getattr(served_call, last)()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", lambda *_a, **_k: run_guarded("click", read_meanwhile))
    args = {**FILES, **ON_NO_CONTROL, "click_method": method}
    out = tools.dispatch_tool(PRESS[0], args, session_key=DESK, attested=True, allowed=allowed)
    assert "was read again while this call waited. Nothing was done." in out, out
    assert tools.REFUSAL_READ_AGAIN in out and "Save" in out, out
    assert held.snapshot().sky_clicked == frozenset(), "kept back is not tried"


@pytest.mark.parametrize("key", [DESK, OTHER], ids=["the desktop agent", "another chat"])
@pytest.mark.parametrize("when", ["before the driver", "as the driver finds it"])
@pytest.mark.parametrize(
    "tool, args, method, harms",
    [
        ("computer_click", {}, "click", True),
        ("computer_perform_action", {"action": "AXPress"}, "perform_action", True),
        ("computer_set_value", {"value": "x"}, "set_value", True),
        ("computer_type_text", {"text": "x"}, "type_text", True),
        ("computer_press_key", {"key": "space"}, "press_key", True),
        ("computer_scroll", {"direction": "down"}, "scroll", False),
    ],
)
def test_a_yes_to_a_number_is_for_its_reading_until_the_act(
    fake, held, monkeypatch, tool: str, args: Any, method: str, harms: bool, when: str, key: str
) -> None:
    """The person allowed Remove of two lines. The first takes its line away while the second is on
    its way, and Remove of the line below has that number by then."""
    from kiro_crew.computer_use import served_call

    _lists(fake, "Ana", "Ben", "Cleo")
    _get_state(key)
    held.start_run(DESK)
    index = cu_service.get_shared_service().index
    allowed = card_control.in_window(index.held(FAKE_FILES_APP.window_key, session_key=key))
    sends = getattr(fake, method)

    def the_first_is_done() -> bool:
        monkeypatch.setattr(fake, "frontmost", lambda _app: True)
        _lists(fake, "Ben", "Cleo")
        _get_state(key)
        return True

    def acts(*given: Any, **kwargs: Any) -> Any:
        if when != "before the driver":
            the_first_is_done()
            try:
                served_call.check()
                served_call.check_over()
            except ComputerUseError as exc:
                return DriverResult(ok=False, text=str(exc))
        return sends(*given, **kwargs)

    monkeypatch.setattr(fake, method, acts)
    if when == "before the driver":
        monkeypatch.setattr(fake, "frontmost", lambda _app: the_first_is_done())
    second = {**FILES, "element_index": 4, **args}
    out = tools.dispatch_tool(tool, second, session_key=key, attested=True, allowed=allowed)
    assert len(_calls(fake, method)) == (0 if harms else 1), out
    if harms:
        assert "was read again while this call waited. Nothing was done." in out, out
        assert tools.REFUSAL_READ_AGAIN in out and "Cleo" in out, out


@pytest.mark.parametrize(
    ("args", "meanwhile"),
    [
        (PRESS[1], "another call dropped it"),
        (PRESS[1], "another control has the number"),
        # Of a place with no control the rows do not tell what a drawing shows now.
        ({**FILES, "x": 300, "y": 200}, "another call read the window"),
        # The point is of no read at all, so that one says nothing of it.
        ({**FILES, "x": 300, "y": 200}, "the first read of the window"),
    ],
)
def test_a_call_whose_read_is_gone_after_the_wait_does_not_act(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, args: dict, meanwhile: str
) -> None:
    if meanwhile != "the first read of the window":
        _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    index, passes = cu_service.get_shared_service().index, held._wait

    def long_wait(secs: float) -> None:
        passes(secs)
        if meanwhile == "another call dropped it":
            index.invalidate(FAKE_FILES_APP.window_key, session_key=DESK)
            return
        if meanwhile == "another control has the number":
            _lists(fake, "Ana", "Ben")
        _get_state(DESK)

    held._wait = long_wait
    out = tools.dispatch_tool(PRESS[0], args, session_key=DESK, attested=True)
    assert _calls(fake, PRESS[2]) == []
    assert tools.REFUSAL_READ_AGAIN in out and "Fake Files" in out, out


@pytest.mark.parametrize("by", ["number", "point"])
@pytest.mark.parametrize(
    "found",
    ["the same", "another", "the same, allowed on a card", "the same, judged", "another, judged"],
)
def test_a_call_goes_on_when_another_one_read_the_same_during_the_wait(
    fake, held, idle: Idle, by: str, found: str
) -> None:
    """Two presses of one message: the reply to the first reads the window while the second waits."""
    shows, args = (_lists, FIRST) if by == "number" else (_shows, {**FILES, **ON_SAVE})
    names, others = (("Ana", "Ben"), ("Ben", "Ana")) if by == "number" else (("Save",), ("Delete",))
    if "judged" in found and by == "number":
        shows = partial(_lists, button="Open")  # a press of Remove would have asked
    shows(fake, *names)
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    index, passes = cu_service.get_shared_service().index, held._wait
    read = index.held(FAKE_FILES_APP.window_key, session_key=DESK)
    allowed: Any = None
    if "card" in found:
        allowed = card_control.in_window(read)
    if "judged" in found:  # as Approve for me lets it through, without a card
        allowed = commit_rule.judged(DESK, PRESS[0], args)
        assert allowed is not None

    def long_wait(secs: float) -> None:
        passes(secs)
        shows(fake, *(others if "another" in found else names))
        _get_state(DESK)

    held._wait = long_wait
    out = tools.dispatch_tool(PRESS[0], args, session_key=DESK, attested=True, allowed=allowed)
    if found in ("the same", "the same, judged"):
        assert len(_calls(fake, "click")) == 1, out
        return
    assert _calls(fake, "click") == [], out
    assert tools.REFUSAL_READ_AGAIN in out, out


def test_computer_use_turned_off_during_the_wait_ends_the_call(
    fake, held, idle: Idle, keystone
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    passes = held._wait

    def turned_off(secs: float) -> None:
        keystone(enabled=False)  # in the file itself, so no Stop comes with it
        passes(secs)

    held._wait = turned_off
    out = tools.dispatch_tool(PRESS[0], PRESS[1], session_key=DESK, attested=True)
    assert tools.REFUSAL_DISABLED in out, out
    assert _calls(fake, "click") == []


def _looks_before_the_click(fake: Any) -> int:
    """How often the window was read between the agent's own read and the click. A click by number
    has one such read here, for the fingerprint, which a Mac checks as it finds the control."""
    names = [name for name, _ in fake.calls]
    return names[: names.index("click")].count("snapshot") - 1


@pytest.mark.parametrize("does", ["a scroll", "a click", "a click, then Allow"])
def test_a_point_on_the_same_control_is_clicked_after_the_person_used_the_window(
    fake, held, person: Person, does: str
) -> None:
    _shows(fake, "Save")
    _read_and_run(held)
    person.scrolls() if does == "a scroll" else person.clicks()
    if does == "a click, then Allow":
        person.clicks(panel=True)
    out = _click(**ON_SAVE, click_method="app_post")
    assert len(_calls(fake, "click")) == 1, out
    assert _looks_before_the_click(fake) == 1
    assert _calls(fake, "snapshot")[1]["want_image"] is False
    assert "person" not in out, "nobody is told of the second look"
    assert held.snapshot().state == RUN_RUNNING


@pytest.mark.parametrize("does", ["a scroll", "a click, then Allow"])
@pytest.mark.parametrize("found", ["another", "beside", "no control", "no window"])
def test_a_point_on_something_else_is_refused_with_the_window_as_it_is(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, does: str, found: str
) -> None:
    _shows(fake, "Save")
    _read_and_run(held)
    if does == "a scroll":
        person.scrolls()
    else:
        person.clicks()
        person.clicks(panel=True)
    if found == "no window":
        monkeypatch.setattr(cu_service.ComputerUseService, "look_again", lambda *_args: None)
    elif found == "another":
        _shows(fake, "Delete")
    elif found == "beside":
        _shows(fake, "Save", at=80.0)
    # Of a place with no control the rows do not tell what a drawing shows now.
    point = ON_NO_CONTROL if found == "no control" else ON_SAVE
    out = _click(**point, click_method="app_post")
    assert _calls(fake, "click") == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and "Documents" in out, out
    assert held.snapshot().state == RUN_RUNNING
    # The window that came with it is a new read, so a point chosen from it is good.
    out = _click(**point, click_method="app_post")
    assert len(_calls(fake, "click")) == 1, out


@pytest.mark.parametrize("found", ["the same", "another", "switched off", "another by then"])
def test_a_point_pressed_as_the_control_there_is_held_to_what_the_agent_saw(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    """A Mac presses the control at the point. That comes after the look for what the person
    changed, and what it refuses stays refused."""
    control = PointHit("AXButton", "Save", (54.0, 12.0, 44.0, 24.0), found != "switched off")
    monkeypatch.setattr(fake, "point_click_roles", frozenset({"AXButton"}))
    monkeypatch.setattr(fake, "posts_points", True)
    monkeypatch.setattr(fake, "window_bounds", lambda _app: FAKE_WINDOW_BOUNDS)
    monkeypatch.setattr(fake, "point_target", lambda *_args, **_kwargs: control)
    _shows(fake, "Save")
    _read_and_run(held)
    person.clicks()
    if found == "another":
        _shows(fake, "Delete")
    elif found == "another by then":
        person.before = person.clicks
    out = _click(**ON_SAVE)
    if found == "the same":
        (sent,) = _calls(fake, "click")
        assert (sent["method"], sent["point"]) == (CLICK_METHOD_ACCESSIBILITY, None), out
        return
    assert _calls(fake, "click") == [], out
    assert ("disabled" if found == "switched off" else POINT_OLD) in out, out


@pytest.mark.parametrize("old", [False, True], ids=["still fresh", "ran out"])
@pytest.mark.parametrize("clicked", [False, True], ids=["typed", "clicked, then typed"])
@pytest.mark.parametrize("then", ["the same", "one just like it", "Stop"])
def test_a_click_that_waited_is_still_for_the_very_control_its_card_named(
    fake, held, idle: Idle, person: Person, monkeypatch: pytest.MonkeyPatch, clicked, then: str, old
) -> None:
    """The yes is for that control alone, so it is asked about after the wait, not before."""
    there = [PointHit("AXButton", "Save", (54.0, 12.0, 44.0, 24.0), True, itself=7)]
    _as_a_mac(fake, monkeypatch)
    monkeypatch.setattr(fake, "point_target", lambda *_args, **_kwargs: there[0])
    _shows(fake, "Save")
    _read_and_run(held)
    args = {**FILES, **ON_SAVE}
    named = tools.control_at_point(args, session_key=DESK)
    assert named is not None and (named.name, named.itself) == ("Save", 7)
    if clicked:
        person.clicks()
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    passes, waits = held._wait, []

    def wait(secs: float) -> None:
        waits.append(secs)
        passes(secs)
        if old:
            later = SimpleNamespace(monotonic=lambda: time.monotonic() + 120.0)
            monkeypatch.setattr(cu_index, "time", later)
        if then == "Stop":
            held.stop()
        elif then == "one just like it":
            there[0] = replace(there[0], itself=8)

    held._wait = wait
    out = tools.dispatch_tool(
        "computer_click", args, session_key=DESK, attested=True, allowed=named
    )
    assert waits and len(_calls(fake, "click")) == (then == "the same"), out
    if then == "one just like it":
        assert card_control.MADE_ANEW.format(app="Fake Files") in out, out


@pytest.mark.parametrize("does", ["nothing", "a click", "Stop"])
def test_what_the_person_does_while_a_judged_point_is_looked_at_keeps_the_press_back(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, does: str
) -> None:
    """A driver looks at what is at the point right before the press, and that takes a moment."""
    control = PointHit("AXButton", "Save", (54.0, 12.0, 44.0, 24.0), True)
    acts = {"nothing": lambda: None, "a click": person.clicks, "Stop": held.stop}
    looks, sends = [], person._send

    def look(*_args: Any, **_kwargs: Any) -> PointHit:
        looks.append(control)
        if len(looks) == 2:  # the first one is before the driver's turn
            acts[does]()
        return control

    def press(*args: Any, **kwargs: Any) -> DriverResult:
        may = tools.served_call.current().press
        if why := may():
            return DriverResult(ok=False, text=why)
        # The first press of a double click can show as theirs: only a Stop keeps the second back.
        person.clicks()
        assert may() is None
        held.stop()
        assert may()
        return sends(*args, **kwargs)

    monkeypatch.setattr(fake, "point_click_roles", frozenset({"AXButton"}))
    monkeypatch.setattr(fake, "point_target", look)
    monkeypatch.setattr(person, "_send", press)
    _shows(fake, "Save")
    _read_and_run(held)
    args = {**FILES, **ON_SAVE, "click_method": "app_post"}
    allowed = commit_rule.judged(DESK, "computer_click", args)
    out = tools.dispatch_tool(
        "computer_click", args, session_key=DESK, attested=True, allowed=allowed
    )
    # One look before the driver's turn, and one each time it asks.
    assert len(looks) == (4 if does == "nothing" else 2), out
    assert len(_calls(fake, "click")) == (does == "nothing"), out


def _lists(fake: Any, *names: str, down: float = 0.0, button: str = "Remove") -> None:
    """Fake Files with a line for each of *names*: the name, and *button* beside it."""
    lines = []
    for line, name in enumerate(names):
        y = 40.0 + 30.0 * line + down
        lines += [
            FakeNode(role="AXStaticText", value=name, frame=(20.0, y, 80.0, 20.0)),
            FakeNode(role="AXButton", title=button, frame=(200.0, y, 60.0, 20.0)),
        ]
    window = FakeNode(
        role="AXWindow", title="People", frame=(0.0, 0.0, 900.0, 600.0), children=tuple(lines)
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)


#: The number of the first button of :func:`_lists`.
FIRST = {**FILES, "element_index": 2}


@pytest.mark.parametrize("number", [2, 1], ids=["its button", "its name"])
@pytest.mark.parametrize("does", ["a scroll", "a click", "a click, then Allow", "a key"])
@pytest.mark.parametrize("found", ["the same", "scrolled", "sorted", "one", "no window"])
def test_a_press_by_number_is_on_the_line_it_was_chosen_on(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, does: str, found: str, number: int
) -> None:
    """The name is a text without a title, so what it says is all that tells it."""
    _lists(fake, "Ana", "Ben")
    _read_and_run(held)
    {"a scroll": person.scrolls, "a key": person.types}.get(does, person.clicks)()
    if does == "a click, then Allow":
        person.clicks(panel=True)
    if found == "scrolled":
        _lists(fake, "Ana", "Ben", down=-12.0)
    elif found == "sorted":
        _lists(fake, "Ben", "Ana")
    elif found == "one":
        _lists(fake, "Ben")
    elif found == "no window":
        monkeypatch.setattr(cu_service.ComputerUseService, "look_again", lambda *_args: None)
    press = {**FILES, "element_index": number}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    if found in ("the same", "scrolled"):
        assert len(_calls(fake, "click")) == 1, out
        assert "person" not in out, "nobody is told of the second look"
        return
    assert _calls(fake, "click") == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and "People" in out, out
    assert held.snapshot().state == RUN_RUNNING
    # The window that came with it is a new read, so a number chosen from it is good.
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out


def _rows(fake: Any, *names: str, button: str = "Remove") -> None:
    """Fake Files with a row for each of *names*, and *button* in it unless the name has a dot."""
    rows = []
    for at, name in enumerate(names):
        y = 40.0 + 30.0 * at
        said = FakeNode(role="AXStaticText", value=name, frame=(20.0, y, 80.0, 20.0))
        press = FakeNode(role="AXButton", title=button, frame=(200.0, y, 60.0, 20.0))
        inside = (said,) if "." in name else (said, press)
        rows.append(FakeNode(role="AXRow", frame=(0.0, y, 300.0, 30.0), children=inside))
    window = FakeNode(
        role="AXWindow", title="People", frame=(0.0, 0.0, 900.0, 600.0), children=tuple(rows)
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)


#: The button of the first row of :func:`_rows`, by its number and by its place.
BOTH_WAYS = pytest.mark.parametrize(
    "by",
    [{"element_index": 3}, {"x": 450, "y": 168, "click_method": "app_post"}],
    ids=["by number", "by point"],
)


@pytest.mark.parametrize("button", ["Remove", "Open"])
@pytest.mark.parametrize("seen_by", ["another call", "nobody else"])
@BOTH_WAYS
@pytest.mark.parametrize(
    "read, then, told",
    [
        ("Ana", "Eve Ana", False),
        ("Ana Ben", "Ben", False),
        ("Ana", "Eve", False),
        ("Ana", "Ana Sum.", True),
    ],
    ids=["one came in above", "one went", "one took its place", "one without the button came in"],
)
def test_a_line_that_came_in_since_the_read_is_not_taken_for_the_one_in_it(
    fake, held, person: Person, by: Any, read: str, then: str, told: bool, seen_by: str, button: str
) -> None:
    """The button of a new first line has the number and the place of the only one there was. And
    what deletes is for all that the window had, once they did something."""
    _rows(fake, *read.split(), button=button)
    _read_and_run(held)
    person.types()
    passes = held._wait

    def wait(secs: float) -> None:
        passes(secs)
        _rows(fake, *then.split(), button=button)
        if seen_by == "another call":
            _get_state(DESK)

    held._wait = wait
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    pressed = told and button == "Open"
    assert len(_calls(fake, "click")) == pressed, out
    if not pressed:
        other = seen_by == "another call" and not told
        why = "was read again while this call waited" if other else POINT_OLD
        assert why in out and tools.REFUSAL_READ_AGAIN in out and then.split()[0] in out, out


@BOTH_WAYS
@pytest.mark.parametrize("cut", [False, True], ids=["read to its end", "not read to its end"])
def test_the_only_one_in_a_part_of_the_window_may_be_one_of_several(
    fake, held, person: Person, by: Any, cut: bool
) -> None:
    """Another with its name can stand where no read got to, so the rows must be the same."""
    person.cut = cut
    _rows(fake, "Ana", "Saving.", button="Open")
    _read_and_run(held)
    person.scrolls()
    _rows(fake, "Ana", "Saved.", button="Open")
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == (not cut), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is cut, out
    assert READ_ALL not in out, out


@BOTH_WAYS
@pytest.mark.parametrize("button", ["Delete", "Open"])
@pytest.mark.parametrize("does", ["something", "nothing"])
def test_what_deletes_is_not_told_by_a_part_of_the_window(
    fake, held, person: Person, by: Any, button: str, does: str
) -> None:
    """All that was read is as it was. What they wrote can stand where no read got to. The refusal
    says how to go on, and once all of it was read the press goes out, whatever they do."""
    person.cut, press = True, {**FILES, **by}
    _rows(fake, "Ana", button=button)
    _read_and_run(held)
    if does == "something":
        person.types()
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    pressed = button == "Open" or does == "nothing"
    assert len(_calls(fake, "click")) == pressed, out
    assert (f"{POINT_OLD}{READ_ALL} {tools.REFUSAL_READ_AGAIN}" in out) is not pressed, out
    if not pressed:
        person.cut = False
        _get_state(DESK)
        person.types()
        out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
        assert len(_calls(fake, "click")) == 1, out


@pytest.mark.parametrize("then", ["Ana", "Eve Ana"], ids=["the same", "one came in above"])
def test_the_only_one_is_looked_at_again_when_they_scroll_as_the_driver_finds_it(
    fake, held, person: Person, then: str
) -> None:
    """A row that a scroll brings in has the number by then. The same rows refuse nothing."""
    _rows(fake, "Ana")
    _read_and_run(held)

    def meanwhile() -> None:
        person.scrolls()
        _rows(fake, *then.split())

    person.before = meanwhile
    press = {**FILES, "element_index": 3}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    if then == "Ana":
        assert len(_calls(fake, "click")) == 1, out
        assert _looks_before_the_click(fake) == 2, "the one for the fingerprint, and one more"
        return
    assert _calls(fake, "click") == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and "Eve" in out, out


def test_what_they_do_during_that_look_hands_back_the_window(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A large window takes longer to read than their hands are taken to be there after a click."""
    _rows(fake, "Ana")
    _read_and_run(held)
    looks = cu_service.ComputerUseService.look_again

    def slow(*args: Any) -> Any:
        seen = looks(*args)
        person.clicks()
        held._wait(3.0)
        return seen

    monkeypatch.setattr(cu_service.ComputerUseService, "look_again", slow)
    person.before = person.scrolls
    press = {**FILES, "element_index": 3}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert _calls(fake, "click") == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out


@BOTH_WAYS
@pytest.mark.parametrize("names", ["Ana", "Ana Ben"], ids=["the only one", "one of several"])
def test_a_click_reads_the_window_no_more_often_when_nobody_did_anything(
    fake, held, person: Person, by: Any, names: str
) -> None:
    _rows(fake, *names.split())
    _read_and_run(held)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out
    assert _looks_before_the_click(fake) == ("element_index" in by)


def _accounts(fake: Any, *names: str) -> None:
    """Fake Files with a group for each of *names*, and the same people in each."""
    groups = []
    for at, name in enumerate(names):
        top, lines = 40.0 + 120.0 * at, []
        for y, who in ((top + 30.0, "Ana"), (top + 60.0, "Ben")):
            lines += [
                FakeNode(role="AXStaticText", value=who, frame=(20.0, y, 80.0, 20.0)),
                FakeNode(role="AXButton", title="Remove", frame=(200.0, y, 60.0, 20.0)),
            ]
        said = FakeNode(role="AXStaticText", value=name, frame=(20.0, top, 80.0, 20.0))
        people = FakeNode(role="AXList", children=tuple(lines))
        groups.append(FakeNode(role="AXGroup", children=(said, people)))
    fake.stage_tree(
        FAKE_FILES_APP.key,
        FakeNode(role="AXWindow", title="Accounts", children=tuple(groups)),
    )


@pytest.mark.parametrize("rows, names, at", [(_lists, "#1 #2", 2), (_accounts, "Work Home", 5)])
def test_rows_that_differ_only_by_a_number_or_their_group_are_not_taken_for_each_other(
    fake, held, person: Person, rows: Any, names: str, at: int
) -> None:
    rows(fake, *names.split())
    _read_and_run(held)
    person.clicks()
    rows(fake, *reversed(names.split()))
    press = {**FILES, "element_index": at}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert _calls(fake, "click") == [] and POINT_OLD in out, out


@pytest.mark.parametrize("moved", [True, False])
def test_a_long_list_that_shows_another_part_hands_back_the_window(
    fake, held, person: Person, moved: bool
) -> None:
    """Its rows can read alike, and the driver would look for the number in the part read before."""
    _lists(fake, "Ana", "Ana", button="Open")
    person.rows = ListRows("com.apple.Notes", "notes", 0, 2, 900)
    _read_and_run(held)
    person.scrolls()
    if moved:
        person.rows = replace(person.rows, start=2, stop=4)
    out = tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == (0 if moved else 1), out
    assert (POINT_OLD in out) is moved, out


@pytest.mark.parametrize("cut", [False, True], ids=["one of several", "not read to its end"])
@pytest.mark.parametrize("looked", [True, False])
@pytest.mark.parametrize("when", ["before", "meanwhile"])
def test_a_scroll_while_the_driver_finds_the_row_hands_back_the_window(
    fake, held, person: Person, when: str, looked: bool, cut: bool
) -> None:
    """The next row can have the number by then, so the agent is shown the window as it is."""
    person.cut, button = cut, "Open" if cut else "Remove"
    _lists(fake, *(["Ana"] if cut else ["Ana", "Ben"]), button=button)
    _read_and_run(held)
    if looked:
        person.clicks()

    def scrolls() -> None:
        if when == "meanwhile":
            person.clock.now = time.monotonic() + 1  # after the driver's question
        person.scrolls()
        _lists(fake, *(["Cem"] if cut else ["Ben", "Cem"]), button=button)

    setattr(person, when, scrolls)
    out = tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
    assert _calls(fake, "click") == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and "Cem" in out, out
    if when == "before":
        person.before = lambda: None
        out = tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
        assert len(_calls(fake, "click")) == 1, out


@pytest.mark.parametrize("does, goes_on", [("types", True), ("clicks", False), ("scrolls", False)])
def test_typing_in_another_window_of_the_app_keeps_no_press_by_number_back(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, does: str, goes_on: bool
) -> None:
    monkeypatch.setattr(fake, "keys_elsewhere", lambda _app: True)
    _lists(fake, "Ana", "Ben")
    _read_and_run(held)
    person.types()
    person.before = getattr(person, does)
    out = tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == (1 if goes_on else 0), out


@pytest.mark.parametrize("does", ["a scroll", "a reading by another call"])
@pytest.mark.parametrize(
    "tool, args, method, goes_on",
    [
        ("computer_type_text", {"text": "Ana"}, "type_text", True),
        ("computer_press_key", {"key": "return"}, "press_key", False),
    ],
)
def test_nothing_cuts_a_text_that_has_its_field(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    method: str,
    goes_on: bool,
    does: str,
) -> None:
    """Once it has the focus, the number of one of several fields means nothing to the rest. A key
    can be a press first, and look for its control again when that press is not taken."""
    from kiro_crew.computer_use import served_call

    fields = [FakeNode(role="AXTextField", title="Name", traits=("editable",)) for _ in range(2)]
    window = FakeNode(role="AXWindow", title="People", children=tuple(fields))
    fake.stage_tree(FAKE_FILES_APP.key, window)
    _read_and_run(held)
    sends, allowed = getattr(fake, method), None
    if does != "a scroll":
        index = cu_service.get_shared_service().index
        allowed = card_control.in_window(index.held(FAKE_FILES_APP.window_key, session_key=DESK))

    def in_parts(*given: Any, **kwargs: Any) -> Any:
        served_call.check()  # as the field gets the focus, or before the press
        person.scrolls() if does == "a scroll" else _get_state(DESK)
        try:
            served_call.check()  # as each part goes out, or before the key
        except ComputerUseError as exc:
            return DriverResult(ok=False, text=str(exc))
        return sends(*given, **kwargs)

    monkeypatch.setattr(fake, method, in_parts)
    field = {**FILES, "element_index": 2, **args}
    out = tools.dispatch_tool(tool, field, session_key=DESK, attested=True, allowed=allowed)
    assert len(_calls(fake, method)) == (1 if goes_on else 0), out
    why = POINT_OLD if does == "a scroll" else "was read again while this call waited"
    assert (why in out) is not goes_on, out


@pytest.mark.parametrize(
    "tool, args, method, stops",
    [
        ("computer_perform_action", {"action": "AXPress"}, "perform_action", True),
        ("computer_set_value", {"value": "x"}, "set_value", True),
        ("computer_scroll", {"direction": "down"}, "scroll", False),
    ],
)
def test_every_verb_with_a_number_but_a_scroll_is_held_to_its_line(
    fake, held, person: Person, tool: str, args: Any, method: str, stops: bool
) -> None:
    _lists(fake, "Ana", "Ben")
    _read_and_run(held)
    person.clicks()
    _lists(fake, "Ben", "Ana")
    out = tools.dispatch_tool(tool, {**FIRST, **args}, session_key=DESK, attested=True)
    assert (POINT_OLD in out) is stops, out
    assert len(_calls(fake, method)) == (0 if stops else 1), out


@pytest.mark.parametrize(
    "why, costs", [("the only one", 1), ("another app", 0), ("nothing done", 0)]
)
def test_a_press_by_number_costs_a_second_look_only_when_it_can_be_another(
    fake, held, person: Person, why: str, costs: int
) -> None:
    person.front = why != "another app"
    _lists(fake, "Ana", *(() if why == "the only one" else ("Ben",)))
    _read_and_run(held)
    if why != "nothing done":
        person.types()
    walks = []
    looks = cu_service.ComputerUseService.look_again
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            cu_service.ComputerUseService,
            "look_again",
            lambda *args: walks.append(1) or looks(*args),
        )
        out = tools.dispatch_tool("computer_click", FIRST, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out
    assert len(walks) == costs


@pytest.mark.parametrize("ends", ["from_x", "to_x"])
def test_both_ends_of_a_drag_are_looked_at(fake, held, person: Person, ends: str) -> None:
    _shows(fake, "Save")
    _read_and_run(held)
    person.scrolls()
    drag = {**FILES, "from_x": 280, "from_y": 140, "to_x": 294, "to_y": 140}
    drag = {**drag, "click_method": "app_post", ends: 700}
    out = tools.dispatch_tool("computer_drag", drag, session_key=DESK, attested=True)
    assert _calls(fake, "drag") == [] and POINT_OLD in out, out


@pytest.mark.parametrize("found", ["the same", "scrolled", "no control"])
def test_a_scroll_over_a_window_behind_has_the_point_looked_at_again(
    fake, held, person: Person, found: str
) -> None:
    """It moves the rows there, and says nothing of where it was: they may have read elsewhere."""
    person.front = False
    _shows(fake, "Save")
    _read_and_run(held)
    person.scrolls()
    if found == "scrolled":
        _shows(fake, "Save", at=80.0)
    out = _click(**ON_NO_CONTROL if found == "no control" else ON_SAVE, click_method="app_post")
    assert (POINT_OLD in out) is (found == "scrolled"), out
    assert len(_calls(fake, "click")) == (0 if found == "scrolled" else 1)


def test_work_in_another_app_after_the_second_look_keeps_no_click_back(
    fake, held, person: Person
) -> None:
    _shows(fake, "Save")
    _read_and_run(held)
    person.front = False  # they went to another app and type there, now and as the click is sent
    person.types()
    person.meanwhile = person.types
    out = _click(**ON_SAVE, click_method="app_post")
    assert len(_calls(fake, "click")) == 1, out


@pytest.mark.parametrize("in_the_app", [True, False])
def test_a_click_that_one_on_the_panel_hides_right_before_the_act_is_counted(
    fake, held, person: Person, in_the_app: bool
) -> None:
    _shows(fake, "Save")
    _read_and_run(held)

    def meanwhile() -> None:
        person.clock.now = time.monotonic() + 1  # after the driver's question
        if in_the_app:
            person.clicks()
        person.clicks(panel=True)

    person.meanwhile = meanwhile
    out = _click(**ON_SAVE, click_method="app_post")
    assert (REFUSAL_POINT_OLD in out) is in_the_app, out
    assert len(_calls(fake, "click")) == (0 if in_the_app else 1)


def test_allow_alone_causes_no_second_look(fake, held, person: Person) -> None:
    _read_and_run(held)
    person.clicks(panel=True)
    out = _click(**ON_NO_CONTROL, click_method="app_post")
    assert len(_calls(fake, "click")) == 1, out
    assert _looks_before_the_click(fake) == 0


def test_a_count_that_cannot_be_told_costs_a_look_and_no_refusal(
    fake, held, person: Person
) -> None:
    person.told = False
    _read_and_run(held)
    out = _click(**ON_NO_CONTROL, click_method="app_post")
    assert len(_calls(fake, "click")) == 1, out
    assert _looks_before_the_click(fake) == 1
    # It was there at the read, and is not now.
    person.told = True
    _get_state(DESK)
    person.told = False
    out = _click(**ON_NO_CONTROL, click_method="app_post")
    assert len(_calls(fake, "click")) == 2, out
    # What was looked at then is another thing after all.
    _shows(fake, "Save")
    _get_state(DESK)
    _shows(fake, "Delete")
    out = _click(**ON_SAVE, click_method="app_post")
    assert len(_calls(fake, "click")) == 2 and POINT_OLD in out, out


def test_an_app_the_owner_took_off_the_list_during_the_wait_is_refused(
    fake, held, idle: Idle, keystone
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    passes = held._wait

    def changes(secs: float) -> None:
        keystone(allowed_apps=["Fake Draw"])
        passes(secs)

    held._wait = changes
    tools.dispatch_tool(PRESS[0], PRESS[1], session_key=DESK, attested=True)
    assert _calls(fake, "click") == []


def test_a_mouse_that_moves_during_the_wait_keeps_the_pointer(
    fake, held, idle: Idle, clock: Clock
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    drag = {
        **FILES,
        "from_x": 300,
        "from_y": 200,
        "to_x": 320,
        "to_y": 220,
        "click_method": "global",
    }
    # It moves right after the first look at the pointer rule.
    asked: list[int] = []

    def moves(event_type: int) -> float:
        asked.append(event_type)
        return 0.0 if event_type == CG_EVENT_MOUSE_MOVED and asked.count(event_type) > 1 else 9.0

    held._idle_reader = moves
    out = tools.dispatch_tool("computer_drag", drag, session_key=DESK, attested=True)
    assert REFUSAL_PERSON_ACTIVE in out, out
    assert _calls(fake, "drag") == []


@pytest.mark.parametrize("ends", ["stop", "shutdown"])
def test_what_ends_a_wait_ends_the_call(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    ended: list[bool] = []

    def end(_secs: float) -> None:
        held.stop() if ends == "stop" else ended.append(True)

    held._wait = end
    stopping = SimpleNamespace(is_set=lambda: bool(ended))
    monkeypatch.setattr("kiro_crew.shutdown_event", stopping)
    text = tools.dispatch_tool(KEYS[0], KEYS[1], session_key=DESK, attested=True)
    assert (REFUSAL_STOPPED if ends == "stop" else REFUSAL_NOT_RUNNING) in text
    assert _calls(fake, "type_text") == []


def test_a_desktop_launch_names_the_launched_app(fake, held) -> None:
    held.start_run(DESK)
    out = tools.dispatch_tool("computer_launch_app", DRAW, session_key=DESK, attested=True)
    assert _calls(fake, "launch_app"), out
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Draw", 4104)


@pytest.mark.parametrize(
    "tool, args",
    [
        ("computer_launch_app", DRAW),
        ("computer_click", {**FILES, "element_index": 4}),
        ("computer_get_state", FILES),
    ],
)
def test_the_runs_calls_leave_what_is_drawn(
    fake, held, monkeypatch: pytest.MonkeyPatch, tool, args
) -> None:
    from kiro_crew.computer_use.desktop_agent import drawing

    _get_state(DESK)
    held.start_run(DESK)
    ends: list[str] = []
    monkeypatch.setattr(drawing, "_shared", SimpleNamespace(end=lambda *why: ends.append(why[0])))
    tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert ends == []


def test_another_sessions_launch_names_no_target(fake, held) -> None:
    held.start_run(DESK)
    tools.dispatch_tool("computer_launch_app", DRAW, session_key=OTHER, attested=True)
    assert _calls(fake, "launch_app")
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


def test_a_launch_that_finds_the_app_running_names_no_target(fake, held) -> None:
    held.start_run(DESK)
    out = tools.dispatch_tool("computer_launch_app", FILES, session_key=DESK, attested=True)
    assert "already" in out.lower(), out
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


def test_a_click_after_the_panels_own_input_goes_through(
    fake, held, idle: Idle, clock: Clock
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    click = {**FILES, "element_index": 4}
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    clock.now += 2
    # Allow, clicked in the panel, and its mark.
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.02
    held.note_panel_input()
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 2
    assert held.snapshot().state == RUN_RUNNING


def test_a_desktop_pointer_click_is_refused_while_another_sessions_is_in_flight(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _get_state(DESK)
    _get_state(OTHER)
    held.start_run(DESK)
    inside, release = threading.Event(), threading.Event()
    clicked = fake.click
    blocked: list[bool] = []

    def click_that_holds_the_first_call(*args: Any, **kwargs: Any) -> Any:
        if not blocked:
            blocked.append(True)
            inside.set()
            assert release.wait(timeout=10)
        return clicked(*args, **kwargs)

    monkeypatch.setattr(fake, "click", click_that_holds_the_first_call)
    global_click = {**FILES, "x": 300, "y": 200, "click_method": "global"}
    other_out: list[str] = []
    other = threading.Thread(
        target=lambda: other_out.append(
            tools.dispatch_tool("computer_click", global_click, session_key=OTHER, attested=True)
        )
    )
    other.start()
    try:
        assert inside.wait(timeout=10)
        idle.by_type[CG_EVENT_MOUSE_MOVED] = 0.1
        text = tools.dispatch_tool("computer_click", global_click, session_key=DESK, attested=True)
    finally:
        release.set()
        other.join(timeout=10)
    assert not other.is_alive()
    assert REFUSAL_POINTER_BUSY in text
    assert len(_calls(fake, "click")) == 1 and other_out


# ── a real click on an app behind another one ──

POINT = {"x": 300, "y": 200}
NOT_WITH_THE_MOUSE = "the real mouse was not used"


def _click(key: str = DESK, app: "dict[str, str]" = FILES, **args: Any) -> str:
    body = {**app, **POINT, **args}
    return tools.dispatch_tool("computer_click", body, session_key=key, attested=True)


@pytest.fixture
def behind(fake, held, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A running ask of the desktop chat, with every app behind another one."""
    monkeypatch.setattr(fake, "frontmost", lambda _app: False)
    _get_state(DESK)
    held.start_run(DESK)
    return fake


@pytest.mark.parametrize("front", [False, None])
@pytest.mark.parametrize("count", [1, 2])
def test_a_real_click_on_an_app_behind_waits_for_a_sky_click(
    behind, monkeypatch: pytest.MonkeyPatch, front: "bool | None", count: int
) -> None:
    monkeypatch.setattr(behind, "frontmost", lambda _app: front)
    text = _click(click_method="global", click_count=count)
    assert NOT_WITH_THE_MOUSE in text and "sky_click" in text
    assert text.startswith("Error: This app is not in front") is (front is False)
    assert ("Could not tell whether this app is in front" in text) is (front is None)
    assert _calls(behind, "click") == []
    _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global", click_count=count)
    assert len(_calls(behind, "click")) == 2


def test_a_sky_click_the_driver_refuses_counts_as_tried(
    behind, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = DriverResult(ok=False, text="no such click on this system")
    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", lambda *_args, **_kwargs: refused)
        assert refused.text in _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global")


def test_a_sky_click_that_never_reached_the_driver_does_not_count(
    behind, monkeypatch: pytest.MonkeyPatch
) -> None:
    def moved(*_args: Any, **_kwargs: Any) -> None:
        raise ComputerUseError("the window moved")

    with monkeypatch.context() as patch:
        patch.setattr(cu_service.ComputerUseService, "check_point_frame", moved)
        assert "the window moved" in _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_sky_click_that_the_person_kept_back_does_not_count(
    behind, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing was sent, which says nothing about whether the app takes one."""
    from kiro_crew.computer_use import served_call

    clock.now = time.monotonic() + 10  # the snapshot's own clock

    def scrolled(*_args: Any, **_kwargs: Any) -> DriverResult:
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = 0.0
        return DriverResult(ok=False, text=str(served_call.current().refusal()))

    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", scrolled)
        assert REFUSAL_POINT_OLD in _click(click_method="sky_click")
    idle.by_type.clear()
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_triple_sky_click_does_not_count(behind, monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver refuses it before anything is posted, so nothing was tried."""
    refused = DriverResult(ok=False, text="two clicks at most")
    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", lambda *_args, **_kwargs: refused)
        assert refused.text in _click(click_method="sky_click", click_count=3)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_sky_click_counts_for_its_own_window_only(behind) -> None:
    login = {"app": "Fake Login"}
    tools.dispatch_tool("computer_get_state", login, session_key=DESK, attested=True)
    _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE in _click(app=login, click_method="global")


@pytest.mark.parametrize("method", ["auto", "app_post"])
def test_another_background_click_does_not_open_the_real_one(behind, method: str) -> None:
    _click(click_method=method)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_an_auto_click_that_went_on_to_sky_click_counts_as_tried(
    behind, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(behind, "point_click_roles", frozenset({"AXButton"}))
    monkeypatch.setattr(behind, "posts_points", True)
    monkeypatch.setattr(behind, "window_bounds", lambda _app: FAKE_WINDOW_BOUNDS)
    monkeypatch.setattr(behind, "point_target", lambda *_, **__: "no control there")
    monkeypatch.setattr(behind, "under_sky_click", lambda *_: ())
    _click()
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global")
    assert len(_calls(behind, "click")) == 2


def test_a_resume_keeps_what_was_tried_and_the_next_ask_starts_empty(behind, held) -> None:
    _click(click_method="sky_click")
    held.pause()
    held.resume()
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global")
    held.start_run(DESK)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


@pytest.mark.parametrize("args", [{"mouse_button": "right"}, {"click_count": 3}])
def test_a_real_click_that_sky_click_has_no_form_of_is_not_asked(behind, args: Any) -> None:
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global", **args)
    assert len(_calls(behind, "click")) == 1


def test_a_real_drag_and_another_chats_real_click_are_not_asked(behind) -> None:
    drag = {"from_x": 300, "from_y": 200, "to_x": 320, "to_y": 220, "click_method": "global"}
    tools.dispatch_tool("computer_drag", {**FILES, **drag}, session_key=DESK, attested=True)
    assert len(_calls(behind, "drag")) == 1
    _get_state(OTHER)
    _click(OTHER, click_method="global")
    assert len(_calls(behind, "click")) == 1


# ── no run going ──

CLICK_4 = {**FILES, "element_index": 4}
ACTS = (
    ("computer_click", CLICK_4),
    ("computer_click", {**FILES, "x": 300, "y": 200, "click_method": "global"}),
    ("computer_type_text", {**CLICK_4, "text": "hi"}),
    ("computer_launch_app", DRAW),
)


def _acted(fake: Any) -> int:
    return sum(len(_calls(fake, name)) for name in ("click", "type_text", "launch_app"))


def test_a_sub_agent_acting_after_its_parents_turn_ended_is_refused(fake, held, keystone) -> None:
    """A background ``spawn_run`` child is a desktop session through its parent, and its
    parent's turn end took the Stop away: it acts no more."""
    keystone(**OFF)
    _get_state(CHILD)
    held.start_run(DESK)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=CHILD, attested=True)
    assert len(_calls(fake, "click")) == 1, "while the run is going the child acts under it"
    held.turn_ended(DESK)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=CHILD, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 1
    # Its reads still answer, and the screenshot is still withheld from it.
    seen = _get_state(CHILD)
    assert "Fake Files" in seen and OBS_SUPPRESSED_DESKTOP_NOTE in seen


@pytest.mark.parametrize("tool, args", ACTS)
def test_a_turn_on_the_desktop_chat_that_no_ask_started_acts_on_nothing(
    fake, held, tool: str, args: dict[str, Any]
) -> None:
    """The chat page, a channel or an injected event (a sub-agent's completion, a cron
    notification, an auto-nudge) ran the desktop chat's turn, or the gateway restarted
    under it: no ask set a run going, so nothing it does to an app is sent. A
    pointer-moving click meets this before the pointer rule."""
    _get_state(DESK)
    text = tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert _acted(fake) == 0
    assert "Fake Files" in _get_state(DESK)
    # Any other session is untouched.
    _get_state(OTHER)
    tools.dispatch_tool(tool, args, session_key=OTHER, attested=True)
    assert _acted(fake) == 1


def test_the_desktop_chats_next_turn_after_the_run_ended_acts_on_nothing(fake, held) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK, attested=True)
    held.turn_ended(DESK)
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert len(_calls(fake, "click")) == 1


# ── a later request's run is that request's alone ──


def _b_after_a(held: Hold) -> None:
    """Desktop chat A's request ran and its turn ended; then the person chose New
    request and started desktop chat B."""
    held.start_run(DESK)
    held.turn_ended(DESK)
    held.start_run(DESK_B)


@pytest.mark.parametrize("caller", [CHILD, DESK], ids=["a_child_of_a", "a_itself"])
def test_an_ended_requests_lineage_acts_on_nothing_while_the_next_runs(
    fake, held, caller: str
) -> None:
    """B's run gives A's work no permission back: A's own chat, and a background
    child A started before its turn ended, are refused as a request that ended."""
    _get_state(caller)
    _b_after_a(held)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=caller, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 0
    # Nothing A did named B's app.
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)
    # A Pause and a Resume of B hand A nothing either.
    held.pause()
    held.resume()
    assert held.snapshot().state == RUN_RUNNING
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=caller, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert _acted(fake) == 0
    # Its reads still answer.
    assert "Fake Files" in _get_state(caller)


@pytest.mark.parametrize("caller", [CHILD_B, DESK_B], ids=["a_child_of_b", "b_itself"])
def test_the_running_requests_own_lineage_acts(fake, held, caller: str) -> None:
    _get_state(caller)
    _b_after_a(held)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=caller, attested=True)
    assert len(_calls(fake, "click")) == 1
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


@pytest.mark.parametrize("caller", [LOST, "unresolved:4242"], ids=["lost_parent", "unresolved"])
def test_a_caller_whose_request_cannot_be_named_acts_on_nothing(fake, held, caller: str) -> None:
    """While B runs, a caller nothing can trace to B's chat (a parent the lookup cannot
    read, a key the shim could not resolve) is a desktop session, and it is refused."""
    _get_state(caller)
    held.start_run(DESK_B)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=caller, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 0


def test_the_screenshot_switch_still_covers_an_ended_requests_lineage(fake, held, keystone) -> None:
    keystone(**OFF)
    _b_after_a(held)
    for caller in (CHILD, DESK, LOST, CHILD_B):
        seen = _get_state(caller)
        assert OBS_SUPPRESSED_DESKTOP_NOTE in seen, caller
    assert all(call["want_image"] is False for call in _calls(fake, "snapshot"))
    assert list(fake.shots.iterdir()) == []


def test_a_launch_by_a_caller_the_hold_did_not_check_names_no_target(
    fake, held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a caller step 1c checked names the run's target: a launch the
    classification answered "not a desktop session" for at step 1c stays one, even when
    a second reading would now answer otherwise."""
    from kiro_crew.computer_use import desktop_agent

    held.start_run(DESK_B)
    asked: list[str] = []

    def first_no_then_yes(key: str, *, attested: bool) -> Any:
        asked.append(key)
        return desktop_agent.DesktopCaller(desktop=len(asked) > 1, root=None)

    monkeypatch.setattr(desktop_agent, "desktop_caller", first_no_then_yes)
    tools.dispatch_tool("computer_launch_app", DRAW, session_key=OTHER, attested=True)
    assert _calls(fake, "launch_app")
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


# ── the keystone write ──


def test_the_keystone_patch_takes_only_a_json_bool() -> None:
    assert keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}) == {
        STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True
    }
    assert keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}) == {
        STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False
    }
    for bad in ("true", 1, None, [True]):
        with pytest.raises(KeystoneFieldRefused) as refused:
            keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: bad})
        assert refused.value.code == "invalid_field_type"


@pytest.mark.asyncio
async def test_the_owner_turns_screenshots_off_in_the_keystone(home: Path, mock_sel) -> None:
    async with _client() as client:
        body = await (await client.get("/api/computer-use/config")).json()
        assert body["desktop_agent_screenshots"] is True
        resp = await client.put(
            "/api/computer-use/config", json={STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}
        )
        body = await resp.json()
    assert resp.status == 200
    assert body["desktop_agent_screenshots"] is False
    stored = json.loads((home / "computer_use.json").read_text(encoding="utf-8"))
    assert stored[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS] is False


@pytest.mark.asyncio
async def test_an_app_token_cannot_turn_screenshots_on(home: Path, mock_sel) -> None:
    from aiohttp import web

    @web.middleware
    async def app_token(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"], request["user"] = "some-app", "app:some-app"
        return await handler(request)

    app = web.Application(middlewares=[app_token])
    app.router.add_put("/api/computer-use/config", cu_api.api_computer_use_config_save)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put(
            "/api/computer-use/config", json={STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}
        )
    assert resp.status == 403
    assert not (home / "computer_use.json").exists()


@pytest.mark.asyncio
async def test_turning_computer_use_off_stops_the_run(
    home: Path, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.dashboard.handlers.sessions as sessions_mod

    async def _no_reset(_request: Any) -> int:
        return 0

    monkeypatch.setattr(sessions_mod, "_reset_all_sessions", _no_reset)
    held.start_run(DESK)
    async with _client() as client:
        resp = await client.put("/api/computer-use/config", json={"enabled": False})
    assert resp.status == 200
    assert (held.snapshot().state, held.snapshot().reason) == ("stopped", "computer_use_off")


@pytest.mark.asyncio
async def test_the_enable_change_reads_the_keystone_off_the_event_loop(
    home: Path, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import kiro_crew.dashboard.handlers.sessions as sessions_mod

    async def _no_reset(_request: Any) -> int:
        return 0

    on_loop: list[bool] = []
    real_is_enabled = enable_state.is_enabled

    def is_enabled_off_the_loop(*args: Any, **kwargs: Any) -> bool:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real_is_enabled(*args, **kwargs)

    monkeypatch.setattr(sessions_mod, "_reset_all_sessions", _no_reset)
    monkeypatch.setattr(enable_state, "is_enabled", is_enabled_off_the_loop)
    held.start_run(DESK)
    async with _client() as client:
        resp = await client.put("/api/computer-use/config", json={"enabled": False})
    assert resp.status == 200
    assert held.snapshot().state == "stopped"
    assert on_loop and not any(on_loop)


@pytest.mark.parametrize("key", [DESK, OTHER])
@pytest.mark.parametrize("again", [False, True])
def test_a_driver_about_to_act_learns_that_the_person_pressed_stop(
    fake, held, monkeypatch: pytest.MonkeyPatch, key: str, again: bool
) -> None:
    """A driver reads and waits between step 1c and its first key. A new ask in the same
    chat does not let the old call through."""
    _get_state(key)
    held.start_run(DESK)
    asked: list["str | None"] = []
    pressed = fake.press_key

    def press_key(app, rec, spec, *, budget=None):
        ask = tools.served_call.current().refusal
        asked.append(ask())
        held.stop()
        if again:
            held.start_run(DESK)
        asked.append(ask())
        return pressed(app, rec, spec, budget=budget)

    monkeypatch.setattr(fake, "press_key", press_key)
    args = {**FILES, "element_index": 4, "key": "return"}
    tools.dispatch_tool("computer_press_key", args, session_key=key, attested=True)
    refused = REFUSAL_NOT_RUNNING if again else REFUSAL_STOPPED
    assert asked == [None, refused if key == DESK else None]
