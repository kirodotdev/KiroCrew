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
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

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

from kiro_crew import mcp_computer
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import enable_state, gate
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_MOUSE_MOVED,
    PANEL_INPUT_SETTLE_SECS,
    REASON_TAKEOVER,
    REFUSAL_NOT_RUNNING,
    REFUSAL_PAUSED,
    REFUSAL_PERSON_ACTIVE,
    REFUSAL_POINTER_BUSY,
    REFUSAL_STOPPED,
    RUN_PAUSED,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.computer_use.types import (
    OBS_SCREENSHOT,
    OBS_SUPPRESSED_DESKTOP_NOTE,
    OBS_SUPPRESSED_NOTE,
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    ComputerUseError,
    DriverResult,
)
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.dashboard.handlers.computer_use import KeystoneFieldRefused, keystone_patch
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

PAYLOAD_SCREENSHOT = gate.PAYLOAD_SCREENSHOT
DESK = "dashboard:chat-1-100"
OTHER = "dashboard:chat-2-100"
#: A background ``spawn_run`` child of the desktop chat.
CHILD = "subagent:child-1"
#: A second desktop chat (New request), and a child of it.
DESK_B = "dashboard:chat-3-100"
CHILD_B = "subagent:child-b"
#: A sub-agent whose parent the lookup cannot read.
LOST = "subagent:lost"
DESKTOP_SLOTS = (DESK, DESK_B)
PARENTS: dict[str, "str | None"] = {CHILD: DESK, CHILD_B: DESK_B, LOST: None}
FILES = {"app": "Fake Files"}
DRAW = {"app": "Fake Draw"}
LOGIN = {"app": "Fake Login"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Idle:
    def __init__(self) -> None:
        self.by_type: dict[int, float] = {}

    def __call__(self, event_type: int) -> float:
        return self.by_type.get(event_type, 3600.0)


@pytest.fixture
def keystone(home: Path):
    def write(**extra: Any) -> None:
        body = {"enabled": True, **extra}
        (home / "computer_use.json").write_text(json.dumps(body), encoding="utf-8")

    write()
    return write


@pytest.fixture
def fake(keystone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    shots = tmp_path / "shots"
    shots.mkdir()
    monkeypatch.setattr(cu_service, "_shot_dir", lambda: str(shots))

    def fresh() -> None:
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()

    fresh()
    backend = cu_backend.get_shared_backend()
    assert isinstance(backend, FakeComputerUseBackend)
    backend.shots = shots  # type: ignore[attr-defined]
    monkeypatch.setattr(backend, "frontmost", lambda _app: True)
    try:
        yield backend
    finally:
        fresh()


@pytest.fixture
def idle() -> Idle:
    return Idle()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def held(idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    def settle(secs: float) -> None:
        # The settle wait passes the time on the injected clock, not the real one.
        clock.now += secs

    fresh = Hold(idle_reader=idle, frontmost=lambda pid: True, clock=clock, settle_wait=settle)
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    identity.install_lookups(
        slot_origin=lambda key: "desktop_agent" if key in DESKTOP_SLOTS else "",
        parent_of=lambda key: PARENTS.get(key, ""),
    )
    try:
        yield fresh
    finally:
        fresh.reset()
        identity.clear_lookups()


def _calls(backend: Any, name: str) -> list[dict[str, Any]]:
    return [kwargs for method, kwargs in backend.calls if method == name]


def _get_state(key: str) -> str:
    return tools.dispatch_tool(
        "computer_get_state", {**FILES, "screenshot": True}, session_key=key, attested=True
    )


# ── the tool surface ──


def test_the_tool_list_is_still_the_twelve_tools() -> None:
    assert [tool["name"] for tool in mcp_computer._tool_definitions()] == [
        "computer_list_apps",
        "computer_list_windows",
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


def test_a_desktop_session_gets_no_image_and_no_file(fake, held) -> None:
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


def test_the_switch_on_gives_the_desktop_session_its_screenshot(fake, held, keystone) -> None:
    keystone(**{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True})
    text = _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is True
    assert len(list(fake.shots.iterdir())) == 1
    assert OBS_SUPPRESSED_DESKTOP_NOTE not in text


@pytest.mark.parametrize("value", ["true", 1, "yes", None, [True]])
def test_only_a_literal_true_turns_the_switch_on(fake, held, keystone, value: Any) -> None:
    keystone(**{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: value})
    assert enable_state.desktop_agent_screenshots() is False
    _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is False
    assert list(fake.shots.iterdir()) == []


def test_the_leaf_reads_off_from_an_unreadable_keystone(home: Path) -> None:
    (home / "computer_use.json").write_text("{not json", encoding="utf-8")
    assert enable_state.desktop_agent_screenshots() is False
    assert enable_state.desktop_agent_screenshots({"desktop_agent_screenshots": True}) is True


def test_the_channels_drop_only_the_screenshot_for_a_desktop_session(fake, held) -> None:
    desk = gate.permitted_observation_channels(session_key=DESK)
    other = gate.permitted_observation_channels(session_key=OTHER)
    assert OBS_SCREENSHOT not in desk
    assert other - desk == {OBS_SCREENSHOT}
    assert gate.withheld_screenshot_note(session_key=DESK) == OBS_SUPPRESSED_DESKTOP_NOTE
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_NOTE


def test_the_ceiling_reads_whether_the_running_call_was_attested(fake, held) -> None:
    """While a desktop turn is live an unattested call is a desktop caller's."""
    from kiro_crew.computer_use import desktop_agent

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
    from kiro_crew.computer_use import desktop_agent

    def broken(_session_key: str, *, attested: bool) -> bool:
        raise RuntimeError("keystone unreadable")

    monkeypatch.setattr(desktop_agent, "screenshots_withheld", broken)
    assert OBS_SCREENSHOT not in gate.permitted_observation_channels(session_key=OTHER)
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_DESKTOP_NOTE


def test_the_ceiling_drops_an_image_that_reached_a_desktop_reply(fake, held) -> None:
    payload = {PAYLOAD_SCREENSHOT: "/tmp/shot.jpeg", "tree": "kept", "screenshot_bytes": 9}
    dropped = gate.apply_observation_ceiling(payload, session_key=DESK)
    assert not dropped.get(PAYLOAD_SCREENSHOT)
    assert not dropped.get("screenshot_bytes")
    assert dropped["tree"] == "kept"
    assert payload[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"
    kept = gate.apply_observation_ceiling(payload, session_key=OTHER)
    assert kept[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"


def test_a_launch_refresh_takes_no_image_for_a_desktop_session(fake, held) -> None:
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


def test_a_desktop_sessions_click_names_the_target_for_the_takeover_poll(fake, held) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


def test_a_desktop_sessions_window_listing_leaves_the_takeover_poll_where_it_is(fake, held) -> None:
    """Listing another app's windows acts on nothing, so it does not name that app as
    the run's target: the takeover poll keeps to the apps the run has driven, and the
    listed app is not one of them."""
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    text = tools.dispatch_tool("computer_list_windows", LOGIN, session_key=DESK, attested=True)
    assert "window_id 8802" in text, text
    run = held.snapshot()
    assert [(app.app, app.pid) for app in run.driven] == [("Fake Files", 4101)]
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


@pytest.mark.parametrize(
    "move, refusal",
    [("stop", REFUSAL_STOPPED), ("pause", REFUSAL_PAUSED), ("turn_ended", REFUSAL_NOT_RUNNING)],
)
def test_a_held_run_refuses_the_desktop_sessions_window_listing_as_it_refuses_a_click(
    fake, held, move: str, refusal: str
) -> None:
    """``computer_list_windows`` reads, but it is in ``MUTATING_TOOLS``, so the hold
    refuses it in a stopped, paused or ended run as it refuses a click, before the
    driver lists anything; another session still lists."""
    _get_state(DESK)
    held.start_run(DESK)
    if move == "turn_ended":
        held.turn_ended(DESK)
    else:
        getattr(held, move)()
    text = tools.dispatch_tool("computer_list_windows", LOGIN, session_key=DESK, attested=True)
    assert refusal in text, text
    assert _calls(fake, "list_windows") == []
    assert "window_id 8802" in tools.dispatch_tool(
        "computer_list_windows", LOGIN, session_key=OTHER, attested=True
    )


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


@pytest.mark.parametrize("event_type", [CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN])
def test_the_person_acting_during_a_typed_text_call_pauses_the_run(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch, event_type: int
) -> None:
    """Typed text is posted to the app's pid, so the person's input during it is theirs."""
    _get_state(DESK)
    held.start_run(DESK)
    polled: list[bool] = []
    typed = fake.type_text

    def type_text_while_the_person_acts(*args: Any, **kwargs: Any) -> Any:
        clock.now += 2
        idle.by_type[event_type] = 0.1
        polled.append(held.poll_once())
        return typed(*args, **kwargs)

    monkeypatch.setattr(fake, "type_text", type_text_while_the_person_acts)
    tools.dispatch_tool(
        "computer_type_text",
        {**FILES, "element_index": 4, "text": "hi"},
        session_key=DESK,
        attested=True,
    )
    # Noticed during the call, and decided once it settled: no own-input window
    # claimed it.
    assert polled == [False]
    clock.now += PANEL_INPUT_SETTLE_SECS
    idle.by_type[event_type] += PANEL_INPUT_SETTLE_SECS
    assert held.poll_once() is True
    run = held.snapshot()
    assert (run.state, run.reason) == (RUN_PAUSED, REASON_TAKEOVER)


def test_a_desktop_launch_names_the_launched_app_for_the_takeover_poll(
    fake, held, idle: Idle, clock: Clock
) -> None:
    held.start_run(DESK)
    out = tools.dispatch_tool("computer_launch_app", DRAW, session_key=DESK, attested=True)
    assert _calls(fake, "launch_app"), out
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Draw", 4104)
    # The person typing in the app the run launched takes it back.
    clock.now += 2
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    assert held.poll_once() is False
    clock.now += PANEL_INPUT_SETTLE_SECS
    assert held.poll_once() is True
    assert held.snapshot().reason == REASON_TAKEOVER


@pytest.mark.parametrize(
    "tool, args, session, takes_down",
    [
        ("computer_launch_app", DRAW, DESK, True),
        # It opens no window, so the call never names a target.
        ("computer_launch_app", FILES, DESK, True),
        ("computer_click", {**FILES, "element_index": 4}, DESK, True),
        ("computer_get_state", FILES, DESK, False),
        # Held like a verb, but it changes nothing on the screen.
        ("computer_list_windows", FILES, DESK, False),
        ("computer_launch_app", DRAW, OTHER, False),
    ],
)
def test_the_runs_acting_calls_take_down_what_is_drawn_on_a_window(
    fake, held, monkeypatch: pytest.MonkeyPatch, tool, args, session, takes_down
) -> None:
    from kiro_crew.computer_use import desktop_agent

    _get_state(DESK)
    held.start_run(DESK)
    acted: list[int] = []
    drawn = SimpleNamespace(acted=lambda: acted.append(len(_calls(fake, "launch_app"))))
    monkeypatch.setattr(desktop_agent, "drawings", lambda: drawn)
    tools.dispatch_tool(tool, args, session_key=session, attested=True)
    # As the call begins, so before the app is touched, and again when it is over.
    launched = len(_calls(fake, "launch_app"))
    assert acted == ([0, launched] if takes_down else [])


def test_a_refused_call_takes_nothing_down(fake, held, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.computer_use import desktop_agent

    held.start_run(DESK)
    held.turn_ended(DESK)
    acted: list[int] = []
    drawn = SimpleNamespace(acted=lambda: acted.append(1), run_changed=lambda _run: None)
    monkeypatch.setattr(desktop_agent, "drawings", lambda: drawn)
    tools.dispatch_tool("computer_launch_app", DRAW, session_key=DESK, attested=True)
    assert acted == [] and _calls(fake, "launch_app") == []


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


def test_a_click_inside_the_settle_time_after_a_takeover_is_refused(
    fake, held, idle: Idle, clock: Clock
) -> None:
    """The poll noticed the person's key down; the next click waits for its decision."""
    _get_state(DESK)
    held.start_run(DESK)
    click = {**FILES, "element_index": 4}
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1
    clock.now += 2
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.02
    assert held.poll_once() is False
    clock.now += PANEL_INPUT_SETTLE_SECS / 3
    text = tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert REFUSAL_PAUSED in text
    assert len(_calls(fake, "click")) == 1
    assert (held.snapshot().state, held.snapshot().reason) == (RUN_PAUSED, REASON_TAKEOVER)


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


def test_a_sub_agent_acting_after_its_parents_turn_ended_is_refused(fake, held) -> None:
    """A background ``spawn_run`` child is a desktop session through its parent, and its
    parent's turn end took the Stop and the takeover pause away: it acts no more."""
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
    # Nothing A did named the app B's takeover poll watches.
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


def test_the_screenshot_switch_still_covers_an_ended_requests_lineage(fake, held) -> None:
    _b_after_a(held)
    for caller in (CHILD, DESK, LOST, CHILD_B):
        seen = _get_state(caller)
        assert OBS_SUPPRESSED_DESKTOP_NOTE in seen, caller
    assert all(call["want_image"] is False for call in _calls(fake, "snapshot"))
    assert list(fake.shots.iterdir()) == []


def test_a_launch_by_a_caller_the_hold_did_not_check_names_no_target(
    fake, held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a caller step 1c checked names the takeover poll's target: a launch the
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
async def test_the_owner_turns_screenshots_on_in_the_keystone(home: Path, mock_sel) -> None:
    async with _client() as client:
        body = await (await client.get("/api/computer-use/config")).json()
        assert body["desktop_agent_screenshots"] is False
        resp = await client.put(
            "/api/computer-use/config", json={STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}
        )
        body = await resp.json()
    assert resp.status == 200
    assert body["desktop_agent_screenshots"] is True
    stored = json.loads((home / "computer_use.json").read_text(encoding="utf-8"))
    assert stored[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS] is True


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
