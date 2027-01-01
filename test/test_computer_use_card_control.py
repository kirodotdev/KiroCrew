"""The control an approval card names, and the click that must meet it.

A call numbers its control; its card names it from the reading of the window the call is
checked against (``computer_use/card_control.py``), and the call an Allow was for is
refused when its number has become another control's. Through the real snapshot cache,
dispatcher and dashboard turn, with the fake desktop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _enable
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401 -- fixture by name
from test_computer_use_point_click import point_backend_fixture  # noqa: F401 -- by name
from test_computer_use_point_click import (
    _DRAG,
    _ON_NOTHING,
    _ON_OPEN,
    _ON_SYSTEM_OVER_RENAME,
    _OPEN,
    _ROW,
    _SYSTEM,
    _TREE,
    _hit,
)

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.computer_use import card_control, commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.live_source import driving
from kiro_crew.computer_use.types import (
    SNAPSHOT_TTL_SECS,
    TOOL_DRAG,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.config.loader import TOOL_APPROVAL_TIMEOUT_MAX
from kiro_crew.dashboard import computer_card
from kiro_crew.dashboard.chat_turn.queue_cycle import _end_computer_use_live_turn
from kiro_crew.providers import acp_lifecycle
from kiro_crew.session import SessionManager
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

APP = AppRef(name="Messages", pid=7, bundle_id="com.apple.MobileSMS", window_id=1)
SEND = ElementRec(index=4, role="AXButton", title="Send")


@pytest.fixture(autouse=True)
def a_card_waits_for_its_look(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """However late a worker of a busy host is. The test of the deadline sets its own."""
    _floor_monkeypatch.setattr(computer_card, "LOOK_SECS", default_timeout())


CANCEL = ElementRec(index=4, role="AXButton", title="Cancel")
CLICK = "computer_click"
ARGS = {"app": "Messages", "element_index": 4}


@pytest.fixture(autouse=True)
def fresh_index():
    cu_index.reset_shared_index()
    yield
    cu_index.reset_shared_index()


def _read(
    *records: ElementRec, app: AppRef = APP, session: str = "s", age: float = 0.0, at: float = 0.0
) -> None:
    snap = Snapshot(app=app, elements=records, captured_at=at or time.monotonic() - age)
    snap = render.cleaned(snap)
    cu_index.get_shared_index().put(snap, session_key=session)


def _name(session: str = "s", app: object = "Messages", number: object = 4) -> "str | None":
    """The control's name, ``""`` when only the app is known, or ``None``."""
    control = card_control.name_for(session, app, number)
    if control is None or not control.app:
        return None
    assert control.app == "Messages"
    return control.name


# ── The name ──


def test_the_name_is_the_controls_own_in_this_sessions_live_reading():
    assert _name() is None
    _read(SEND)
    names = ("Messages", " messages ", "com.apple.MobileSMS", "Mess", "Messages#1", "Messages #01")
    assert {_name(app=spelled) for spelled in names} == {"Send"}
    assert _name(app="Messages#12") is None and _name(app="#1") is None
    assert _name(session="other") is None
    assert _name(number=5) == ""
    assert _name(app="Notes") is None and _name(app="") is None and _name(app=None) is None
    # A click at a point numbers none, and is still one in this app.
    assert _name(number=None) == "" and _name(number=True) == ""


def test_a_newer_reading_names_and_an_expired_one_does_not():
    _read(SEND)
    _read(CANCEL)
    assert _name() == "Cancel"
    _read(SEND, age=SNAPSHOT_TTL_SECS + 1)
    assert _name() == ""


def test_of_several_windows_the_one_read_last_names_it():
    other = replace(APP, window_id=2)
    _read(SEND)
    _read(CANCEL, app=other)
    assert _name() == "Cancel"
    _read(SEND)
    assert _name() == "Send"
    # The whole name of an app comes before a part of another's.
    _read(CANCEL, app=AppRef(name="Messages Helper", pid=8, window_id=9))
    assert _name() == "Send"
    # A part that two apps share names neither.
    assert _name(app="Mess") is None


def test_a_window_is_found_by_its_title_as_the_drivers_find_it():
    _read(SEND, app=replace(APP, window_title="Straße in Lisbon"))
    assert _name(app="STRASSE in lisbon") == "Send" and _name(app="Lisbon") == "Send"
    # Of those that a part of a title fits, the one read last, also when it is not the app's.
    _read(CANCEL, app=replace(APP, window_id=2, window_title="Porto and Lisbon"))
    _read(SEND, app=replace(APP, window_id=3, window_title="Inbox"))
    assert _name(app="Lisbon") == "Cancel"
    # A click can give a window another title, which its next reading has.
    at = replace(APP, window_id=4, window_title="Loading")
    snap = Snapshot(app=at, elements=(SEND,), captured_at=time.monotonic(), window_title="Faro")
    cu_index.get_shared_index().put(render.cleaned(snap), session_key="s")
    assert _name(app="Faro") == "Send" and _name(app="Loading") is None
    # Which of two apps a title means, each platform's driver decides in its own way.
    other = AppRef(name="Notes", pid=8, window_id=9, window_title="Lisbon, notes")
    _read(CANCEL, app=other)
    assert _name(app="Lisbon") is None


@pytest.mark.parametrize(
    ("record", "name"),
    [
        (dict(role="AXTextField", title="Message", value="see you at six"), "Message"),
        # A field's content is not its name.
        (dict(role="AXTextField", value="see you at six"), ""),
        (dict(role="AXTextArea", value="see you at six"), ""),
        # Some fields on Linux give what they hold as their name as well.
        (dict(role="textfield", title="see you", value="see you"), ""),
        (dict(role="textfield", title="x" * 90, value="x" * 70), ""),
        # So the name of one whose text did not answer can be that text.
        (dict(role="textfield", title="see you", unread=True), ""),
        (dict(role="textfield", title="Message"), "Message"),
        (dict(role="AXTextField", subrole="AXSecureTextField", value="pw", secure=True), ""),
        (dict(role="AXStaticText", value="pw", secure=True), ""),
        # A password field's title can be the account's name.
        (dict(role="AXTextField", title="me@example.com", value="pw", secure=True), ""),
        # A button that says what it is only in its description.
        (dict(role="AXButton", value="Send", described=True), "Send"),
        (dict(role="AXStaticText", value="Send"), ""),
        (dict(role="AXButton", value="1"), ""),
        # The state of a switch is no text: this one is named 1 and is on.
        (dict(role="radiobutton", title="1", value="1"), "1"),
        # An item of a page's open list has its words as its value.
        (dict(role="AXMenuItem", value="Watercolour"), "Watercolour"),
        # One of a menu on Linux says there whether it is checked.
        (dict(role="menuitem", value="1"), ""),
        # A character between the words is the card's to show.
        (dict(role="AXButton", title="  Send\tnow "), "Send\tnow"),
        (dict(role="AXButton", title="x" * 80), "x" * 59 + "…"),
        (dict(role="AXButton", title=" \n "), ""),
    ],
)
def test_what_names_a_control(record, name):
    _read(ElementRec(index=4, **record))
    assert _name() == name


def test_the_app_is_named_as_a_reply_to_the_agent_names_it():
    secret = github_classic(seed=30)
    app = AppRef(name=f"Keys {secret}", pid=7, window_id=1)
    _read(SEND, app=app)
    named = card_control.name_for("s", "Keys", 4)
    assert named is not None and named.name == "Send"
    assert named.app.startswith("Keys") and secret not in named.app
    # A reading no credential was taken out of names nothing.
    raw = Snapshot(app=app, elements=(SEND,), captured_at=time.monotonic())
    cu_index.get_shared_index().put(raw, session_key="s")
    named = card_control.name_for("s", "Keys", 4)
    assert (named.name, named.app) == ("", "")


# ── The one reading an allowed call may act on ──


def _readings(app: str = "Messages", number: object = 4):
    named = card_control.name_for("s", app, number)
    assert named is not None and named.name == ""
    held = (cu_index.get_shared_index().held(key, session_key="s") for key, _walk in named.readings)
    assert named.readings == {card_control.reading_of(snap) for snap in held}
    return {key for key, _walk in named.readings}


def test_a_call_whose_control_has_no_name_is_held_to_its_reading_too():
    _read(replace(SEND, title=""))
    # Without a name, past the end of the window, and at a point.
    assert _readings() == _readings(number=40) == _readings(number=None) == {APP.window_key}
    _read(SEND, age=SNAPSHOT_TTL_SECS + 1)
    assert _readings() == {APP.window_key}
    # One that can be in either of two apps is for the readings of both.
    other = AppRef(name="Messages Helper", pid=8, window_id=9)
    _read(SEND, app=other)
    assert _readings(app="Mess") == {APP.window_key, other.window_key}


def test_the_walk_of_a_reading_that_ran_out_since_the_check_is_still_its_own():
    budget = SnapshotRequest(max_nodes=7)
    snap = Snapshot(app=APP, elements=(SEND,), captured_at=time.monotonic() - SNAPSHOT_TTL_SECS - 1)
    index = cu_index.get_shared_index()
    index.put(replace(snap, walk_budget=budget), session_key="s")
    svc = SimpleNamespace(index=index)
    assert cu_tools._mutation_walk_budget(svc, APP, session_key="s") == budget


def _for(*readings: "card_control.Reading") -> card_control.NamedControl:
    return card_control.NamedControl("", "", frozenset(readings))


def _walk(number: int) -> card_control.NamedControl:
    return _for(("w", number))


def _release(session: str = "s", tool: str = CLICK, args: dict = ARGS):
    """What the route takes for a call of the turn that runs now."""
    return card_control.release(session, tool, args, driving().turn_of(session))


def test_a_reading_is_held_for_one_call_once():
    first = card_control.hold("s", CLICK, ARGS, _walk(1))
    card_control.hold("s", CLICK, ARGS, _walk(2))
    typed = {**ARGS, "text": "secret"}
    card_control.hold("s", "computer_type_text", typed, _walk(3))
    assert "secret" not in repr(card_control._held)
    # Another session, tool or argument is another call, and uses up nothing. Nor does one
    # that the dispatcher refuses.
    assert _release("other") is None
    assert _release(tool="computer_scroll") is None
    assert _release(args={**ARGS, "element_index": 5}) is None
    assert _release(tool="nothing") is None and _release(args={"element_index": "x"}) is None
    # Two alike are held apart. The newer yes first: the older call can have been cancelled.
    assert _release(args=dict(reversed(ARGS.items()))) == _walk(2)
    assert _release() == _walk(1)
    card_control.drop("s", first)
    assert _release() is None


def test_with_no_room_left_the_new_yes_is_refused_and_no_kept_one_goes(monkeypatch):
    bound = SimpleNamespace(MAX_TRACKED_SESSIONS=2, driving=driving)
    monkeypatch.setattr(card_control, "live_source", bound)
    monkeypatch.setattr(card_control, "MAX_WAITING", 2)
    assert card_control.hold("a", CLICK, ARGS, _walk(1))
    assert card_control.hold("b", CLICK, ARGS, _walk(1))
    assert card_control.hold("c", CLICK, ARGS, _walk(1)) is None  # two sessions have some
    assert card_control.hold("a", CLICK, ARGS, _walk(2))  # one of them can still have more
    assert card_control.hold("a", CLICK, ARGS, _walk(3)) is None  # and has its two
    assert [_release("a"), _release("a"), _release("a")] == [_walk(2), _walk(1), None]
    assert card_control.hold("c", CLICK, ARGS, _walk(1))  # what came makes room
    assert set(card_control._held) == {"b", "c"}


def _end_turn(session: str = "s") -> None:
    """The turn that runs now ends, as its runner ends it."""
    turn = driving().turn_of(session)
    _end_computer_use_live_turn(SimpleNamespace(session_key=session, turn=turn))


def test_a_call_that_comes_after_its_turn_acts_on_no_reading():
    """A stop can pass a call that the engine has sent, and the window can be read again."""
    card_control.hold("s", CLICK, ARGS, _walk(1))
    for _later_turn in range(3):  # however many turns end before it comes
        _end_turn()
    # Another call just like it uses up nothing, so whichever of the two this is, it is refused.
    assert [_release(), _release()] == [card_control.EARLIER] * 2
    assert _release(args={**ARGS, "element_index": 5}) is None
    # A yes of the turn that runs now lets one through.
    card_control.hold("s", CLICK, ARGS, _walk(2))
    assert [_release(), _release()] == [_walk(2), card_control.EARLIER]


def test_a_click_just_like_a_late_one_does_not_let_the_late_one_run(
    home, keystone, fake_backend  # noqa: F811
):
    """A stop passed an allowed click, and a click that needs no card has the same arguments."""
    _enable(keystone)
    args = _files("s")
    ((_s, window),) = cu_index.get_shared_index().keys
    asked = cu_index.get_shared_index().held(window, session_key="s")
    card_control.hold("s", CLICK, args, _for(card_control.reading_of(asked)))
    _end_turn()
    for _comes in ("the other", "the late one"):
        _files("s")  # the number can be another control's now
        clicked, text = _click(fake_backend, args, "s")
        assert not clicked
        assert "allowed in an earlier turn" in text and "a click at a point" in text


def _provider(shuts):
    """A session's provider whose engine is ended by the product's own shutdown."""
    provider = _mock_provider_factory()()
    provider.is_pi_backend = provider.is_goose_backend = provider.is_kas_backend = False
    provider._disposable_work_dir = provider._kas_shutdown_unconfirmed = False
    provider._client = SimpleNamespace(shutdown=shuts, _kas_shutdown_unconfirmed=False)
    provider.shutdown = lambda: acp_lifecycle.shutdown(provider)
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("closes", ["surely", "not surely", "fails"])
@pytest.mark.parametrize(
    "ends",
    [
        "reset",
        "discard_conversation",
        "remove",
        "destroy",
        "destroy_if",
        "reload_provider_factory",
        "reset_after_turns",
    ],
)
async def test_what_never_came_goes_only_with_an_engine_that_surely_ended(
    cfg, ends, closes  # noqa: F811
):
    """A call can come until its engine is gone, however the session was ended."""
    seen: list[int] = []

    async def shuts() -> None:
        # A session that starts under the same key meanwhile keeps what it is allowed.
        card_control.hold("s", CLICK, ARGS, _walk(2), successor)
        seen.append(len(card_control._held["s"]))
        provider._client._kas_shutdown_unconfirmed = closes == "not surely"
        if closes == "fails":
            raise RuntimeError("the engine did not end")

    provider, successor = _provider(shuts), Mock()
    manager = SessionManager(cfg, provider_factory=lambda *_a, **_k: provider)
    answers, _fresh, _resumed = await manager.get_or_create("s")
    card_control.hold("s", CLICK, ARGS, _walk(1), answers)
    if ends in ("reset", "discard_conversation"):
        assert not await getattr(manager, ends)("s", skip_if_busy=True)
    assert seen == [] and len(card_control._held["s"]) == 1  # its turn runs: nothing ended
    manager.release("s")
    more = {
        "destroy_if": ("s", manager.session_generation("s"), lambda: True),
        "reload_provider_factory": (),
        "reset_after_turns": (["s"],),
    }
    with contextlib.suppress(RuntimeError):
        await getattr(manager, ends)(*more.get(ends, ("s",)))
    await async_wait_until(lambda: seen)
    left = [_walk(2)] if closes == "surely" else [_walk(1), _walk(2)]
    await async_wait_until(lambda: [one.named for one in card_control._held["s"]] == left)
    assert seen == [2]


def test_a_reading_cut_to_what_was_shown_is_the_same_one():
    at = time.monotonic()  # some clocks give two readings the same time
    _read(SEND, replace(CANCEL, index=5), at=at)
    cache = cu_index.get_shared_index()
    snap = cache.held(cache.keys[0][1], session_key="s")
    before = card_control.reading_of(snap)
    cache.keep_shown(snap, frozenset({4}), session_key="s")
    assert card_control.reading_of(cache.held(snap.key, session_key="s")) == before
    _read(SEND, replace(CANCEL, index=5), at=at)
    assert card_control.reading_of(cache.held(snap.key, session_key="s")) != before


# ── Through a dashboard turn and the dispatcher ──


def _event(h, args: dict, **attrs):
    event = h._permission_event(title=f"@kirocrew-computer/{CLICK}")
    event.request_id = "req-1"
    event.tool_call_id = "tc-1"
    event.tool_name = CLICK
    event.mcp_server_name = "kirocrew-computer"
    event.raw_tool_params = args
    event.tool_input = json.dumps(args)
    event.raw_params_trusted = event.mcp_identity_trusted = event.shell_classified = True
    event.sub_session_id = ""
    event.native_child_call = False
    for name, value in attrs.items():
        setattr(event, name, value)
    return event


async def _card(tmp_path, args: dict, *, answer="approved", backend=ACP_BACKEND_KAS, **attrs):
    """The card of a click in a chat, answered; returns its fields and the chat's session."""
    import dashboard_approval_helpers as h

    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.state import parse_cls_meta

    builder = h._context_builder()
    builder.hooks._config = SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
    state, client = h._make_state(tmp_path, context_builder=builder)
    client.capabilities = capabilities_for(backend)
    sends, on_yes = attrs.pop("sends", True), attrs.pop("on_yes", None)
    after = attrs.pop("after", None)

    async def _approve(*_a, **_k):
        if on_yes is not None:
            on_yes(session)
        if isinstance(sends, Exception):
            raise sends
        return sends

    client.approve_tool = _approve
    slot = h._make_slot()
    session = effective_session_key(slot)
    prime = attrs.pop("prime", None)
    if prime is not None:
        prime(session)
    h._set_stream(client, [_event(h, args, **attrs), h._complete_event()])
    answerer = asyncio.get_event_loop().create_task(h._answer_approval(slot, "req-1", answer))
    try:
        with h._patch_stats():
            await finished(_run_chat(state, slot, "hello"), "the chat turn completing")
    finally:
        await h._drain(answerer)
    if after is not None:
        after(slot, client)
    row = next(m for m in slot.messages if m.get("role") == "permission")
    return parse_cls_meta(row["cls"]) or {}, session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args",
    [
        ARGS,
        {**ARGS, "element_index": "4"},
        {"tool_id": f"kirocrew-computer::{CLICK}", "arguments": ARGS},
        {"tool_id": f"tool::kirocrew-computer::{CLICK}", "arguments": ARGS},
    ],
)
async def test_the_card_names_the_control(tmp_path, args):
    meta, _session = await _card(tmp_path, args, prime=lambda s: _read(SEND, session=s))
    assert (meta["computer_control"], meta["computer_app"]) == ("Send", "Messages")


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "at"), [(CLICK, {"x": 5, "y": 5}), (TOOL_DRAG, _DRAG)])
async def test_a_click_or_a_drag_at_a_point_names_the_app_and_is_held_to_its_reading(
    tmp_path, tool, at
):
    held, cache = [], cu_index.get_shared_index()
    window = replace(APP, window_title="Trip to Lisbon")
    meta, session = await _card(
        tmp_path,
        {"app": "Lisbon", **at},
        prime=lambda s: _read(SEND, app=window, session=s),
        on_yes=lambda s: held.extend(one.named for one in card_control._held[s]),
        tool_name=tool,
    )
    assert (meta["computer_control"], meta["computer_app"]) == ("", "Messages")
    read = cache.held(window.window_key, session_key=session)
    assert [(named.readings, named.at) for named in held] == [
        ({card_control.reading_of(read)}, None)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["computer_launch_app", "computer_get_state"])
async def test_an_app_to_open_or_read_is_not_looked_for_among_the_windows(tmp_path, tool):
    meta, _session = await _card(
        tmp_path,
        {"app": "Lisbon"},
        prime=lambda s: _read(SEND, app=replace(APP, window_title="Trip to Lisbon"), session=s),
        tool_name=tool,
    )
    assert "computer_app" not in meta


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attrs",
    [
        {"sub_session_id": "child-1"},
        {"mcp_identity_trusted": False},
        {"mcp_server_name": "other-tools"},
        {"backend": ACP_BACKEND_CLAUDE},
        {"tool_name": "computer_nothing"},
    ],
)
async def test_a_call_whose_reading_is_not_known_to_be_the_chats_gets_no_name(tmp_path, attrs):
    meta, _session = await _card(tmp_path, ARGS, prime=lambda s: _read(SEND, session=s), **attrs)
    assert "computer_control" not in meta


def _files(session: str) -> dict:
    """The session reads the fake desktop's window; the arguments of a click in it."""
    cu_tools.dispatch_tool("computer_get_state", {"app": "Files"}, session_key=session)
    ((_s, window),) = cu_index.get_shared_index().keys
    snap = cu_index.get_shared_index().held(window, session_key=session)
    first = next(r for r in snap.elements if r.title and "AXPress" in r.actions)
    return {"app": snap.app.name, "element_index": first.index}


def _click(fake, args: dict, session: str) -> "tuple[bool, str]":
    fake.calls.clear()
    text = cu_tools.dispatch_tool(
        CLICK, args, session_key=session, allowed=_release(session, args=args)
    )
    return "click" in [name for name, _ in fake.calls], text


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", [False, True])
@pytest.mark.parametrize("meanwhile", ["", "read", "other click"])
async def test_an_allowed_click_acts_on_the_reading_its_card_named_and_on_no_other(
    tmp_path, home, keystone, fake_backend, meanwhile, helper  # noqa: F811
):
    """Also a click of a sub-agent in the chat's own session, whose readings are the chat's."""
    _enable(keystone)
    args = _files("dashboard:probe")
    cu_index.reset_shared_index()
    ran = []

    def on_yes(session: str) -> None:
        if meanwhile == "read":
            # The same window with the same controls: the list may have moved up by one row.
            _files(session)
        elif meanwhile:
            # Another call that nobody was asked about runs, and the window is read after it.
            assert _click(fake_backend, {**args, "click_count": 2}, session)[0]
        ran.extend(_click(fake_backend, args, session) for _ in range(2))

    meta, _session = await _card(
        tmp_path, args, prime=_files, on_yes=on_yes, native_child_call=helper
    )
    assert meta["computer_control"] and meta["computer_app"] == args["app"]
    (clicked, text), (again, _text) = ran
    assert clicked is not bool(meanwhile)
    assert ("read again while this call waited" in text) is bool(meanwhile)
    # Refused once, with the window as it is now.
    assert clicked or meta["computer_control"] in text.split("Nothing was done.")[1]
    assert again


def _turn_without_a_card(monkeypatch, by: str, calls: list, approve) -> None:
    """A turn of ``dashboard:chat-1`` whose *calls*, each a tool with its arguments, *by* answers.
    *approve* gets each yes, and the next call is judged only then."""
    from turn_harness import Do, SlotSpec, TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.hooks import HookManager, HooksConfig

    judged = by.endswith("approve for me")
    monkeypatch.setattr("kiro_crew.dashboard.approve_for_me.owner_allows", lambda *_a: judged)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    monkeypatch.setattr("kiro_crew.platform.governance.confirm_tools_unknown_now", lambda: False)

    def prepare(ctx) -> None:
        named = [f"@kirocrew-computer/{tool}" for tool, _args in calls]
        grants = named if by.startswith("a grant") else []
        hooks = HookManager(HooksConfig(auto_approve_tools=grants))
        ctx.state.context_builder = SimpleNamespace(hooks=hooks)
        ctx.provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
        ctx.provider.approve_tool = approve

    asked = [
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id=f"req-{at}",
            title=f"@kirocrew-computer/{tool}",
            tool_name=tool,
            mcp_server_name="kirocrew-computer",
            raw_tool_params=args,
            raw_params_trusted=True,
            mcp_identity_trusted=True,
            shell_classified=True,
            kas_auto_approval="classifier" if by == "approve for me" else "",
        )
        for at, (tool, args) in enumerate(calls)
    ]
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    script = TurnScript(events=[Do(prepare), *asked, done])
    record = asyncio.run(run_turn(script, slot=SlotSpec(trust=by == "trust", yolo=by == "yolo")))
    assert not record.approval_cards


@pytest.mark.parametrize("by", ["trust", "yolo", "a grant", "approve for me"])
def test_a_click_that_needs_no_card_runs_once_though_one_just_like_it_never_came(
    home, keystone, fake_backend, monkeypatch, by  # noqa: F811
):
    """A stop passed an allowed click. The chat goes on without cards and clicks the same: the
    person is not stuck, and of that click and the late one only one presses."""
    _enable(keystone)
    session, ran = "dashboard:chat-1", []
    args = _files(session)
    card_control.hold(session, CLICK, args, _walk(1))
    _end_turn(session)

    async def approve(_request, **_waivers) -> bool:
        # Nothing tells the two apart, so this is each order of them: the late one comes before
        # the yes, or both after it.
        ran.extend(_click(fake_backend, args, session) for _ in range(2))
        return True

    assert not _click(fake_backend, args, session)[0]
    _turn_without_a_card(monkeypatch, by, [(CLICK, args)], approve)
    assert [clicked for clicked, _text in ran] == [True, False]
    assert "allowed in an earlier turn" in ran[1][1]


@pytest.mark.parametrize("by", ["approve for me", "a grant in approve for me"])
@pytest.mark.parametrize(
    ("tool", "more", "meanwhile"),
    [
        (CLICK, {"element_index": 1}, ""),
        (CLICK, {"element_index": 1}, "read"),
        (CLICK, {"element_index": 1}, "first read"),
        (CLICK, {}, ""),
        (CLICK, {}, "read"),
        (CLICK, {}, "first read"),
        (CLICK, {}, "gone"),
        ("computer_press_key", {"element_index": 1, "key": "space"}, ""),
        ("computer_press_key", {"element_index": 1, "key": "Return"}, "read"),
        ("computer_press_key", {"element_index": 1, "key": "space"}, "read"),
        ("computer_perform_action", {"element_index": 1, "action": "AXPress"}, ""),
        ("computer_perform_action", {"element_index": 1, "action": "AXPress"}, "read"),
    ],
)
def test_a_press_that_asks_nobody_runs_only_in_the_reading_that_says_so(
    home, keystone, fake_backend, monkeypatch, by, tool, more, meanwhile  # noqa: F811
):
    """Another call reads the window again before it runs, and Delete is where Preview was."""
    from kiro_crew.testing import fake_computer_use as fakes

    def shows(name: str) -> None:
        button = fakes.FakeNode(
            role="AXButton",
            title=name,
            actions=("AXPress",),
            frame=(10.0, 10.0, 80.0, 40.0),
            focused=True,
        )
        fake_backend.trees[fakes.FAKE_FILES_APP.key] = replace(
            fake_backend.trees[fakes.FAKE_FILES_APP.key], children=(button,)
        )
        cu_tools.dispatch_tool("computer_get_state", {"app": "Files"}, session_key=session)

    _enable(keystone)
    session, ran = "dashboard:chat-1", []
    shows("Preview")
    ((_s, window),) = cu_index.get_shared_index().keys
    snap = cu_index.get_shared_index().held(window, session_key=session)
    if meanwhile == "first read":
        cu_index.reset_shared_index()
    x, y, *_size = fakes.FAKE_WINDOW_BOUNDS
    args = {"app": snap.app.name, **(more or {"x": x + 20, "y": y + 20})}

    async def approve(_request, **_waivers) -> bool:
        if meanwhile == "gone":
            cu_index.get_shared_index().invalidate(window, session_key=session)
        elif meanwhile:
            shows("Delete")
        fake_backend.calls.clear()
        allowed = _release(session, tool, args)
        text = cu_tools.dispatch_tool(tool, args, session_key=session, allowed=allowed)
        did = {name for name, _ in fake_backend.calls}
        ran.append((bool(did & {"click", "press_key", "perform_action"}), text))
        return True

    _turn_without_a_card(monkeypatch, by, [(tool, args)], approve)
    ((pressed, text),) = ran
    assert pressed is not bool(meanwhile), text
    assert ("is not kept any more. Nothing was done." in text) is (meanwhile == "gone")
    again = meanwhile in ("read", "first read")
    assert ("read again while this call waited" in text) is again
    if meanwhile in ("read", "first read"):
        # The agent is shown the window as it is now, and this press asks there.
        assert "Delete" in text.split("Nothing was done.")[1]
        assert commit_rule.commits(session, tool, args)


def _node(role: str, name: str, **more):
    from kiro_crew.testing import fake_computer_use as fakes

    return fakes.FakeNode(role=role, title=name, **more)


def _named_button(name: str, **more):
    return _node("AXButton", name, actions=("AXPress",), frame=(10.0, 10.0, 80.0, 40.0), **more)


def _field(name: str, **more):
    return _node("AXTextField", name, actions=("AXPress",), traits=("editable",), **more)


def _one_message(monkeypatch, fake, by: str, windows: list, calls: list) -> "list[tuple]":
    """Whether each of *calls* pressed, and its reply. They are of one message: the engine asks for
    the next one as soon as the one before is answered, so all are judged by the first of
    *windows*. Each press that runs makes the window the next one of these."""
    from kiro_crew.testing import fake_computer_use as fakes

    session, ran, waiting, left = "dashboard:chat-1", [], list(calls), list(windows)

    def shows_next() -> None:
        if left:
            files = fakes.FAKE_FILES_APP.key
            fake.trees[files] = replace(fake.trees[files], children=tuple(left.pop(0)))

    for verb in ("click", "press_key", "perform_action"):

        def act(*args, _verb=getattr(fake, verb), **kwargs):
            done = _verb(*args, **kwargs)
            shows_next()
            return done

        monkeypatch.setattr(fake, verb, act)
    shows_next()
    cu_tools.dispatch_tool("computer_get_state", {"app": "Files"}, session_key=session)

    async def approve(_request, **_waivers) -> bool:
        waiting.pop()
        for tool, args in calls if not waiting else ():
            fake.calls.clear()
            allowed = _release(session, tool, args)
            text = cu_tools.dispatch_tool(tool, args, session_key=session, allowed=allowed)
            did = {name for name, _ in fake.calls}
            pressed = did & {"click", "press_key", "perform_action"}
            assert not (pressed and text.startswith("Error:")), text
            ran.append((bool(pressed), text))
        return True

    _turn_without_a_card(monkeypatch, by, calls, approve)
    assert len(ran) == len(calls)
    return ran


def _at(number: int, **more) -> dict:
    return {"app": "Files", "element_index": number, **more}


def _point() -> dict:
    from kiro_crew.testing.fake_computer_use import FAKE_WINDOW_BOUNDS

    x, y, *_size = FAKE_WINDOW_BOUNDS
    return {"app": "Files", "x": x + 20, "y": y + 20}


KEY = "computer_press_key"


@pytest.mark.parametrize("by", ["approve for me", "a grant in approve for me"])
@pytest.mark.parametrize(
    ("windows", "calls"),
    [
        # The same button twice.
        ([[_named_button("Next")]], [(CLICK, _at(1))] * 2),
        ([[_named_button("Next")]], [(CLICK, _point())] * 2),
        ([[_named_button("Next")]], [("computer_perform_action", _at(1, action="AXPress"))] * 2),
        # Two controls of one window, whose rows move apart but keep their numbers.
        (
            [[_named_button("Preview"), _field("Search")]],
            [(CLICK, _at(1)), (CLICK, _at(2))],
        ),
        # One key, three times.
        ([[_node("AXTable", "Files", focused=True)]], [(KEY, _at(1, key="Down"))] * 3),
        # A click in a search field, which takes the focus, and Return there.
        (
            [
                [_field("Search"), _node("AXTable", "Files", focused=True)],
                [_field("Search", focused=True), _node("AXTable", "Files")],
            ],
            [(CLICK, _at(1)), (KEY, _at(1, key="Return"))],
        ),
    ],
)
def test_every_press_of_one_message_runs_while_its_control_is_the_same(
    home, keystone, fake_backend, monkeypatch, by, windows, calls  # noqa: F811
):
    _enable(keystone)
    ran = _one_message(monkeypatch, fake_backend, by, windows, calls)
    assert [pressed for pressed, _text in ran] == [True] * len(calls), ran[-1][1]


@pytest.mark.parametrize("by", ["approve for me", "a grant in approve for me"])
@pytest.mark.parametrize(
    ("then", "second"),
    [
        # Its number is Delete's now, or another harmless control's, or nothing's.
        ([_named_button("Delete")], (CLICK, _at(1))),
        ([_named_button("Next")], (CLICK, _at(1))),
        ([_node("AXGroup", "Preview")], (CLICK, _at(1))),
        ([], (CLICK, _at(1))),
        # So is the point.
        ([_named_button("Delete")], (CLICK, _point())),
        # The focus is on Send now, at the number of the key or at another one.
        ([_named_button("Send", focused=True)], (KEY, _at(1, key="Return"))),
        ([_named_button("Send", focused=True)], (KEY, _at(1, key="space"))),
        (
            [_named_button("Preview"), _field("Search"), _named_button("Send", focused=True)],
            (KEY, _at(2, key="Return")),
        ),
        # The focus is where it was, but the key's own number is another field's now, or a list's.
        (
            [_named_button("Preview", focused=True), _field("Notes")],
            (KEY, _at(2, key="BackSpace")),
        ),
        (
            [_named_button("Preview", focused=True), _node("AXList", "Suggestions")],
            (KEY, _at(2, key="Return")),
        ),
        # The control is the same, but Return in it sends now.
        ([_named_button("Preview"), _field("Message", focused=True)], (KEY, _at(2, key="Return"))),
    ],
)
def test_a_later_press_of_one_message_that_would_commit_by_then_is_refused(
    home, keystone, fake_backend, monkeypatch, by, then, second  # noqa: F811
):
    _enable(keystone)
    before = [_named_button("Preview", focused=True), _field("Search")]
    ran = _one_message(monkeypatch, fake_backend, by, [before, then], [(CLICK, _at(1)), second])
    (first, _text), (pressed, text) = ran
    assert first and not pressed, text
    # Nothing is pressed, and the agent is shown the window as it is now.
    assert "read again while this call waited" in text
    assert all(node.title in text.split("Nothing was done.")[1] for node in then)


def test_a_press_with_no_room_to_hold_it_asks(monkeypatch):
    _read(CANCEL)
    seen = commit_rule.judged("s", CLICK, ARGS)
    assert seen and len(seen.controls) == 1 and not commit_rule.commits("s", CLICK, ARGS)
    assert commit_rule.judged("s", CLICK, {**ARGS, "mouse_button": "right"}) is None
    event = SimpleNamespace(tool_name=CLICK)
    monkeypatch.setattr(computer_card, "_call", lambda _event: ARGS)
    assert computer_card._commits(event, "s") == (False, seen)
    monkeypatch.setattr(card_control, "MAX_WAITING", 0)
    assert computer_card._commits(event, "s") == (True, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "attrs", "sent", "kept"),
    [
        (ARGS, {}, True, 1),
        (ARGS, {}, False, 0),
        (ARGS, {"native_child_call": True}, True, 1),
        (ARGS, {"sub_session_id": "helper"}, True, 0),
        (ARGS, {"sub_session_id": "helper", "native_child_call": True}, True, 0),
        ({**ARGS, "element_index": 5}, {}, True, 0),
        ({"element_index": "x"}, {}, True, 0),
    ],
)
async def test_a_yes_without_a_card_is_kept_only_for_a_chats_own_call_like_one_that_waits(
    args, attrs, sent, kept
):
    import dashboard_approval_helpers as h

    async def approve_tool(_request, **_waivers) -> bool:
        return sent

    client = Mock(approve_tool=approve_tool, capabilities=capabilities_for(ACP_BACKEND_KAS))
    event = _event(h, args, **attrs)
    assert await computer_card.approve(client, event, "s") is sent
    assert card_control._held == {}  # none waits
    card_control.hold("s", CLICK, ARGS, _walk(1))
    _end_turn()
    assert await computer_card.approve(client, event, "s") is sent
    assert [one.named for one in card_control._held["s"]] == [_walk(1), *[None] * kept]
    card_control.engine_gone(client)
    assert [one.named for one in card_control._held["s"]] == [_walk(1)]  # another engine's


@pytest.mark.asyncio
@pytest.mark.parametrize("read_since", [False, True])
async def test_a_call_keeps_its_reading_when_its_turn_ends_before_a_worker_takes_it(
    home, keystone, fake_backend, monkeypatch, read_since  # noqa: F811
):
    from kiro_crew.dashboard.handlers import computer_use as route

    _enable(keystone)
    args = _files("s")
    ((_s, window),) = cu_index.get_shared_index().keys
    snap = cu_index.get_shared_index().held(window, session_key="s")
    card_control.hold("s", CLICK, args, _for(card_control.reading_of(snap)))

    async def later(run, _refuse):
        _end_turn()
        if read_since:
            _files("s")
        return run()

    monkeypatch.setattr(route, "_dispatch_off_loop", later)
    body = {"tool": CLICK, "args": args, "session_key": "s"}
    request = SimpleNamespace(
        get={"internal_auth": True}.get,
        headers={"X-Session-Key": "s"},
        path="/api/computer-use/invoke",
        app={},
        json=lambda: asyncio.sleep(0, body),
    )
    fake_backend.calls.clear()
    text = json.loads((await route.api_computer_use_invoke(request)).body)["text"]
    assert ("read again while this call waited" in text) is read_since
    assert ("click" in [name for name, _ in fake_backend.calls]) is not read_since


def test_a_number_of_a_reading_that_ran_out_is_for_no_newer_one(
    home, keystone, fake_backend  # noqa: F811
):
    _enable(keystone)
    args = _files("s")
    cache = cu_index.get_shared_index()
    ((_s, window),) = cache.keys
    snap = cache.held(window, session_key="s")
    cache.put(replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 1), session_key="s")
    named = card_control.name_for("s", args["app"], args["element_index"])
    assert (named.name, named.app) == ("", args["app"])
    card_control.hold("s", CLICK, args, named)
    _files("s")
    clicked, text = _click(fake_backend, args, "s")
    assert not clicked and "read again while this call waited" in text


@pytest.mark.parametrize("gone", [True, False])
def test_a_number_is_for_no_reading_taken_after_its_card_also_when_no_window_fits_the_name(
    home, keystone, fake_backend, gone  # noqa: F811
):
    """The window's reading was dropped, or the driver knows the app by another name."""
    _enable(keystone)
    args = _files("s")
    if gone:
        cu_index.reset_shared_index()
    named = card_control.name_for("s", args["app"] if gone else "Dateien", args["element_index"])
    assert (named.name, named.app, bool(named.readings)) == ("", "", not gone)
    card_control.hold("s", CLICK, args, named)
    if gone:
        _files("s")
    clicked, text = _click(fake_backend, args, "s")
    assert clicked is not gone
    assert ("was not about this window" in text) is gone


@pytest.mark.parametrize("asked", ["this window", "another"])
def test_a_click_at_a_point_runs_in_the_window_its_card_named(
    home, keystone, fake_backend, asked  # noqa: F811
):
    _enable(keystone)
    args = {"app": _files("s")["app"], "x": 5, "y": 5}
    ((_s, window),) = cu_index.get_shared_index().keys
    asked_about = window if asked == "this window" else "other"
    read = cu_index.get_shared_index().held(window, session_key="s")
    assert read is not None
    card_control.hold("s", CLICK, args, _for((asked_about, read.walk)))
    clicked, text = _click(fake_backend, args, "s")
    assert clicked is (asked == "this window")
    assert ("was not about this window" in text) is not clicked
    # That yes is used up: the next one was asked for with the window as it is now.
    assert _click(fake_backend, args, "s")[0]


def _point(at: "tuple[float, float]", **more) -> dict:
    return {"app": FAKE_FILES_APP.name, "x": at[0], "y": at[1], **more}


_BY_NUMBER = {"app": FAKE_FILES_APP.name, "element_index": 2}
_A_DRAG = {"app": FAKE_FILES_APP.name, **_DRAG}


@pytest.mark.parametrize("first", [_point(_ON_OPEN), _BY_NUMBER], ids=["at a point", "by number"])
@pytest.mark.parametrize(
    ("second", "named"),
    [
        pytest.param(_point(_ON_SYSTEM_OVER_RENAME), True, id="named"),
        pytest.param(_point(_ON_NOTHING), False, id="not named"),
        pytest.param(_point(_ON_OPEN, click_count=2), False, id="double click"),
        pytest.param(_point(_ON_OPEN, click_method="app_post"), False, id="named method"),
        pytest.param(_BY_NUMBER, True, id="by number"),
        pytest.param(_A_DRAG, False, id="drag"),
    ],
)
def test_of_two_actions_allowed_beforehand_the_second_waits_for_a_new_card(
    point_backend, first, second, named  # noqa: F811
):
    """The first one can have changed what the person saw of the window, wherever it did."""
    point_backend.posts_points = True

    def allow(args: dict) -> None:
        card = (
            cu_tools.control_at_point(args, session_key="s")
            if "x" in args
            else card_control.name_for("s", args["app"], args.get("element_index"))
        )
        assert card is not None
        assert bool(card.name) is (named if args is second else True)
        assert card_control.hold("s", _tool_of(args), args, card)

    def run(args: dict) -> "tuple[bool, str]":
        point_backend.calls.clear()
        yes = _release("s", _tool_of(args), args)
        text = cu_tools.dispatch_tool(_tool_of(args), args, session_key="s", allowed=yes)
        return {"click", "drag"} & {name for name, _ in point_backend.calls} != set(), text

    _open_at_a_point("s")
    for args in (first, second):
        allow(args)
    assert run(first)[0]
    done, text = run(second)
    assert not done and "was read again while this call waited. Nothing was done." in text
    allow(second)
    assert run(second)[0]


def _tool_of(args: dict) -> str:
    return TOOL_DRAG if "from_x" in args else CLICK


def _open_at_a_point(session: str) -> None:
    cu_tools.dispatch_tool("computer_get_state", {"app": FAKE_FILES_APP.name}, session_key=session)


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", [False, True])
@pytest.mark.parametrize("posts", [True, False], ids=["posts what it cannot press", "refuses it"])
@pytest.mark.parametrize(
    "meanwhile",
    ["", "another control", "one just like it", "disabled", "none", "read", "another action"],
)
async def test_the_card_of_a_click_at_a_point_names_the_control_there_and_the_yes_is_for_it(
    tmp_path, point_backend, posts, meanwhile, helper  # noqa: F811
):
    """Also of a click of a sub-agent in the chat's own session."""
    point_backend.posts_points = posts
    point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself="the first")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    ran = []

    def on_yes(session: str) -> None:
        assert point_backend.requests == []  # the card sent nothing
        if meanwhile == "read":
            _open_at_a_point(session)
        elif meanwhile == "another action":  # one that was allowed before this one
            assert _click(point_backend, _BY_NUMBER, session)[0]
        elif meanwhile == "one just like it":  # the row of the first one was removed
            point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself="the next")
        elif meanwhile == "disabled":
            point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself="the first", enabled=False)
        elif meanwhile == "none":
            del point_backend.hits[_ON_OPEN]
        elif meanwhile:
            point_backend.hits[_ON_OPEN] = _hit(_ROW)
        ran.append(_click(point_backend, args, session))

    meta, session = await _card(
        tmp_path, args, prime=_open_at_a_point, on_yes=on_yes, native_child_call=helper
    )
    assert (meta["computer_control"], meta["computer_app"]) == ("Open", FAKE_FILES_APP.name)
    ((clicked, text),) = ran
    assert clicked is not bool(meanwhile)
    if clicked:
        assert "pressed element 2\n" in text
        return
    read_again = meanwhile in ("read", "another action")
    assert ("was read again while this call waited" in text) is read_again
    if meanwhile == "disabled":
        assert "that point of Fake Files is disabled now. Nothing was done." in text
    elif meanwhile == "one just like it":
        assert "click it by its element_index, not at the point. Nothing was done." in text
    elif not read_again:
        assert "is not at that point of Fake Files any more. Nothing was done." in text
    assert "Rename" in text  # the window as it is now
    # That yes is used up: a new card asks, and names what is there now.
    assert card_control._held.get(session) is None


@pytest.mark.parametrize("by", ["a card", "a card that named none", "no card"])
def test_only_a_yes_that_names_a_control_is_held_to_that_very_one(point_backend, by):  # noqa: F811
    """Under Approve for me a click goes by what the control is, also where that cannot be told."""
    _open_at_a_point("s")
    point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself="the first")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and named.itself == "the first"
    allowed = {
        "a card": named,
        "a card that named none": replace(named, name="", at=None, itself=None),
    }.get(by)
    out = cu_tools.dispatch_tool(CLICK, args, session_key="s", allowed=allowed)
    assert "pressed element 2\n" in out
    (request,) = point_backend.requests
    assert request.resolved_to == ("the first" if by == "a card" else None)


def test_a_control_that_is_made_anew_each_time_is_pressed_by_its_number_on_the_next_card(
    point_backend,  # noqa: F811
):
    """A page that draws its buttons again and again cannot make one click ask without an end."""
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    for made in ("first", "second"):
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself=f"the {made}")
        named = cu_tools.control_at_point(args, session_key="s")
        assert named is not None and card_control.hold("s", CLICK, args, named)
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself=f"after the {made}")
        clicked, text = _click(point_backend, args, "s")
        assert not clicked and "click it by its element_index" in text
    by_number = {"app": args["app"], "element_index": named.at}
    card = card_control.name_for("s", args["app"], named.at)
    assert card is not None and card.name == named.name == "Open"
    assert card_control.hold("s", CLICK, by_number, card)
    assert _click(point_backend, by_number, "s")[0]


@pytest.mark.parametrize("posts", [True, False], ids=["posts what it cannot press", "refuses it"])
@pytest.mark.parametrize("when", ["before the app is asked", "while it is asked"])
@pytest.mark.parametrize("there", ["Open", ""], ids=["named", "not"])
def test_a_click_at_a_point_is_held_to_its_reading_also_while_it_runs(
    point_backend, monkeypatch, there, when, posts  # noqa: F811
):
    """Another call of the chat reads the window meanwhile, and a new button is at the point."""
    point_backend.posts_points = posts
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    if not there:
        del point_backend.hits[_ON_OPEN]
        named = card_control.name_for("s", args["app"], None)
    else:
        named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and named.name == there
    card_control.hold("s", CLICK, args, named)
    cache = cu_index.get_shared_index()
    snap = cache.held(cache.keys[0][1], session_key="s")
    owner, name = (
        (cu_tools.policy, "check_app")
        if when.startswith("before")
        else (point_backend, "point_target")
    )
    real = getattr(owner, name)

    def read_again(*asked, **more):
        cache.put(replace(snap, walk=snap.walk + 1), session_key="s")
        point_backend.hits[_ON_OPEN] = _hit(_OPEN)
        return real(*asked, **more)

    monkeypatch.setattr(owner, name, read_again)
    clicked, text = _click(point_backend, args, "s")
    assert not clicked and "was read again while this call waited. Nothing was done." in text


@pytest.mark.parametrize("read_again", [True, False], ids=["read again", "not read"])
@pytest.mark.parametrize("method", ["global", "app_post"])
@pytest.mark.parametrize("what", ["a click", "a double click", "a drag"])
def test_what_waits_for_the_pointer_is_held_to_its_reading_until_it_has_it(
    point_backend, monkeypatch, what, method, read_again  # noqa: F811
):
    """Another call of the chat reads the window while the allowed one waits for its turn. Its
    window has not moved, and what it shows is not what the person saw."""
    point_backend.posts_points = True
    _open_at_a_point("s")
    args = {
        "a click": _point(_ON_NOTHING),
        "a double click": _point(_ON_NOTHING, click_count=2),
        "a drag": dict(_A_DRAG),
    }[what]
    args["click_method"] = method
    tool = _tool_of(args)
    named = card_control.name_for("s", args["app"], None)
    assert named is not None and card_control.hold("s", tool, args, named)
    cache = cu_index.get_shared_index()
    snap = cache.held(cache.keys[0][1], session_key="s")
    lane, waited = cu_service.ComputerUseService._pointer_lane, []

    @contextlib.contextmanager
    def waits(self, req, verb):
        with lane(self, req, verb):
            waited.append(verb)
            if read_again:
                cache.put(replace(snap, walk=snap.walk + 1), session_key="s")
            yield

    monkeypatch.setattr(cu_service.ComputerUseService, "_pointer_lane", waits)
    point_backend.calls.clear()
    text = cu_tools.dispatch_tool(tool, args, session_key="s", allowed=_release("s", tool, args))
    assert waited == [tool.removeprefix("computer_")], text
    assert bool({"click", "drag"} & {name for name, _ in point_backend.calls}) is not read_again
    said = "was read again while this call waited. Nothing was done." in text
    assert said is read_again, text


@pytest.mark.parametrize("posts", [True, False], ids=["posts what it cannot press", "refuses it"])
@pytest.mark.parametrize("before", ["a button that is gone", "nothing"])
def test_the_card_names_the_control_that_came_to_a_point_just_now(
    monkeypatch, point_backend, before, posts  # noqa: F811
):
    """In Chrome on a Mac a card that asked once named such a button in 0 of 9 tries."""
    point_backend.posts_points = posts
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    old = _hit(_OPEN, title="Next", itself="the one before")
    answers = ["no control there" if before == "nothing" else old]
    real = point_backend.point_target

    def asked(*at, **more):
        return answers.pop() if answers else real(*at, **more)

    monkeypatch.setattr(point_backend, "point_target", asked)
    named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and named.name == "Open" and named.at is not None


@pytest.mark.parametrize("args", [{}, {"click_count": 2}], ids=["one click", "a double click"])
def test_a_point_with_no_control_is_asked_about_twice_and_a_click_there_once(
    monkeypatch, point_backend, args  # noqa: F811
):
    point_backend.posts_points = True
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_NOTHING[0], "y": _ON_NOTHING[1], **args}
    asked, waits = [], []
    real = point_backend.point_target
    monkeypatch.setattr(
        point_backend, "point_target", lambda *at, **more: asked.append(1) or real(*at, **more)
    )
    monkeypatch.setattr(cu_tools.point_click, "time", SimpleNamespace(sleep=waits.append))
    named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and named.at is None
    looks_up = args.get("click_count") is None
    assert (len(asked), len(waits)) == ((2, 1) if looks_up else (0, 0))
    _click(point_backend, args, "s")
    assert (len(asked), len(waits)) == ((3, 1) if looks_up else (0, 0))


def test_a_control_the_system_does_not_tell_from_others_is_not_named(
    point_backend,  # noqa: F811
):
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and named.at is not None
    point_backend.hits[_ON_OPEN] = _hit(_OPEN, itself=None)
    untold = cu_tools.control_at_point(args, session_key="s")
    assert untold == replace(named, name="", at=None, itself=None)


def test_a_click_at_a_point_is_not_made_when_the_reading_of_its_card_was_dropped(
    point_backend,  # noqa: F811
):
    """As after a call that acted and could not read the window again."""
    point_backend.posts_points = True
    _open_at_a_point("s")
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    args["click_method"] = "app_post"
    named = cu_tools.control_at_point(args, session_key="s")
    assert named is not None and card_control.hold("s", CLICK, args, named)
    cache = cu_index.get_shared_index()
    cache.invalidate(cache.keys[0][1], session_key="s")
    clicked, text = _click(point_backend, args, "s")
    assert not clicked and "is not kept any more. Nothing was done." in text


def _aged(window: str, how: str, session: str = "s") -> None:
    """The session's reading of *window* is too old now, and *how* the cache came to know it."""
    cache = cu_index.get_shared_index()
    snap = cache.held(window, session_key=session)
    assert snap is not None
    old = replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 5)
    cache.put(old, session_key=session)
    if how == "swept":
        cache.sweep()
    elif how == "asked for":
        assert cache.get(window, session_key=session) is None


@pytest.mark.parametrize("how", ["not noticed", "asked for", "swept"])
@pytest.mark.parametrize("method", ["global", "app_post"])
@pytest.mark.parametrize("what", ["a click", "a double click", "a drag"])
def test_a_yes_that_comes_late_is_for_the_same_reading(
    point_backend, what, method, how  # noqa: F811
):
    """Nobody read the window again or acted in it: only time went by, as on Linux."""
    _open_at_a_point("s")
    args = {
        "a click": _point(_ON_NOTHING),
        "a double click": _point(_ON_NOTHING, click_count=2),
        "a drag": dict(_A_DRAG),
    }[what]
    args["click_method"] = method
    tool = _tool_of(args)
    named = card_control.name_for("s", args["app"], None)
    assert named is not None and card_control.hold("s", tool, args, named)
    _aged(FAKE_FILES_APP.window_key, how)
    point_backend.calls.clear()
    text = cu_tools.dispatch_tool(tool, args, session_key="s", allowed=_release("s", tool, args))
    assert {"click", "drag"} & {name for name, _ in point_backend.calls}, text


@pytest.mark.parametrize("how", ["not noticed", "asked for", "swept"])
@pytest.mark.parametrize("what", ["the control", "a named way", "a drag"])
def test_where_a_point_is_bound_to_its_reading_a_late_yes_is_told_its_age(
    point_backend, what, how  # noqa: F811
):
    """As on a Mac and on Windows: no press goes by a reading that is too old, and the answer
    does not say that somebody read the window."""
    point_backend.binds_points_to_snapshot = True
    _open_at_a_point("s")
    args = {
        "the control": _point(_ON_OPEN),
        "a named way": _point(_ON_OPEN, click_method="app_post"),
        "a drag": dict(_A_DRAG),
    }[what]
    tool = _tool_of(args)
    named = cu_tools.control_at_point(args, session_key="s") if tool == CLICK else None
    named = named or card_control.name_for("s", args["app"], None)
    assert named is not None and bool(named.name) is (what == "the control")
    assert card_control.hold("s", tool, args, named)
    _aged(FAKE_FILES_APP.window_key, how)
    point_backend.calls.clear()
    text = cu_tools.dispatch_tool(tool, args, session_key="s", allowed=_release("s", tool, args))
    assert not {"click", "drag"} & {name for name, _ in point_backend.calls}
    said, _, shown = text.partition("Nothing was done.")
    assert "s old" in said and "read again" not in said and "Open" in shown


@pytest.mark.parametrize("binds", [True, False])
def test_a_point_judged_in_a_reading_that_expired_is_told_its_age(
    point_backend, binds  # noqa: F811
):
    point_backend.binds_points_to_snapshot = binds
    _open_at_a_point("s")
    args = _point(_ON_NOTHING)
    judged = commit_rule.judged("s", CLICK, args)
    assert judged is not None and card_control.hold("s", CLICK, args, judged)
    _aged(FAKE_FILES_APP.window_key, "not noticed")
    clicked, text = _click(point_backend, args, "s")
    assert not clicked and "s old. Nothing was done." in text


def test_only_another_call_makes_it_another_reading():
    cache, old = cu_index.SnapshotIndex(), time.monotonic() - SNAPSHOT_TTL_SECS - 5

    def held(walk: int, *, age: bool = False) -> "tuple[card_control.Reading, ...]":
        snap = Snapshot(app=APP, elements=(SEND,), captured_at=old if age else time.monotonic())
        cache.put(replace(snap, walk=walk), session_key="s")
        return ((APP.window_key, walk),)

    def same(was: "tuple[card_control.Reading, ...]") -> bool:
        return card_control.same_reading(was, cache.held(APP.window_key, session_key="s"))

    assert same(held(1))
    was = held(2, age=True)
    assert same(was)
    assert cache.get(APP.window_key, session_key="s") is None and same(was)
    was = held(3, age=True)
    cache.sweep()
    assert same(was)
    # Read again, and dropped by a call that acted or by the end of the work.
    was = held(4)
    held(5)
    assert not same(was)
    was = held(6)
    cache.invalidate(APP.window_key, session_key="s")
    assert not same(was)
    was = held(7)
    cache.end_turn(session_key="s")
    assert not same(was)


def test_what_expired_is_still_known_when_the_longest_card_is_answered():
    assert cu_index.EXPIRED_KEEP_SECS >= TOOL_APPROVAL_TIMEOUT_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read_last",
    ["this window", "another of the app", "by another name", "by another name, a named way"],
)
async def test_the_control_at_a_point_is_named_only_in_the_window_the_yes_would_be_for(
    tmp_path, point_backend, monkeypatch, read_last  # noqa: F811
):
    held, real = [], point_backend.resolve_app
    spelled = "Its new title" if read_last.startswith("by another") else FAKE_FILES_APP.name
    no_control = read_last.endswith("a named way")  # its yes is for that window all the same
    way = {"click_method": "global"} if no_control else {}

    def prime(session: str) -> None:
        _open_at_a_point(session)
        if read_last == "another of the app":
            _read(SEND, app=replace(FAKE_FILES_APP, window_id=77), session=session)

    monkeypatch.setattr(point_backend, "resolve_app", lambda _name: real(FAKE_FILES_APP.name))
    meta, _session = await _card(
        tmp_path,
        {"app": spelled, "x": _ON_OPEN[0], "y": _ON_OPEN[1], **way},
        prime=prime,
        on_yes=lambda s: held.extend(one.named for one in card_control._held[s]),
    )
    other = read_last == "another of the app"
    assert (meta["computer_control"], meta["computer_app"]) == (
        "" if other or no_control else "Open",
        FAKE_FILES_APP.name,
    )
    ((window,),) = [dict(named.readings) for named in held]
    assert (window == FAKE_FILES_APP.window_key) is not other


@pytest.mark.asyncio
async def test_a_control_with_no_name_at_a_point_is_the_only_one_its_yes_is_for(
    tmp_path, point_backend  # noqa: F811
):
    point_backend.posts_points = True
    plain = replace(_OPEN, title="")
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(plain, _SYSTEM)))
    point_backend.hits[_ON_OPEN] = _hit(plain)
    args = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
    ran = []

    def on_yes(session: str) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_SYSTEM)
        ran.append(_click(point_backend, args, session)[0])

    meta, _session = await _card(tmp_path, args, prime=_open_at_a_point, on_yes=on_yes)
    assert (meta["computer_control"], meta["computer_app"]) == ("", FAKE_FILES_APP.name)
    assert ran == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why", ["nothing there", "no answer in time", "a fault", "a double click", "a named way"]
)
async def test_the_card_of_a_click_with_no_control_to_name_keeps_its_words(
    tmp_path, point_backend, monkeypatch, why  # noqa: F811
):
    point_backend.posts_points = True
    at = _ON_NOTHING if why == "nothing there" else _ON_OPEN
    args = {"app": FAKE_FILES_APP.name, "x": at[0], "y": at[1]}
    args |= {"a double click": {"click_count": 2}, "a named way": {"click_method": "app_post"}}.get(
        why, {}
    )
    answers, ran, real = threading.Event(), [], point_backend.point_target

    def slow(*asked, **more):
        answers.wait()
        return real(*asked, **more)

    def on_yes(session: str) -> None:
        answers.set()
        monkeypatch.setattr(point_backend, "point_target", real)
        ran.append(_click(point_backend, args, session)[0])

    if why == "no answer in time":
        # The app answers only after this wait has ended, however long it is.
        monkeypatch.setattr(computer_card, "LOOK_SECS", 0.05)  # flake-ok: it always runs out
        monkeypatch.setattr(point_backend, "point_target", slow)
    elif why == "a fault":
        monkeypatch.setattr(point_backend, "point_target", Mock(side_effect=OSError("gone")))
    try:
        meta, _session = await _card(tmp_path, args, prime=_open_at_a_point, on_yes=on_yes)
    finally:
        answers.set()
    assert (meta["computer_control"], meta["computer_app"]) == ("", FAKE_FILES_APP.name)
    assert ran == [True]  # and the click goes on as it did before


@pytest.mark.parametrize("off", ["", "the switch", "the app is denied", "expired", "not read"])
def test_the_app_is_asked_what_is_there_only_where_the_click_would_be_let_through(
    keystone, point_backend, off  # noqa: F811
):
    _open_at_a_point("s")
    cache = cu_index.get_shared_index()
    if off == "the switch":
        keystone.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    elif off == "the app is denied":
        _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.name])
    elif off == "expired":
        snap = cache.held(cache.keys[0][1], session_key="s")
        old = replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 1)
        cache.put(old, session_key="s")
    args = {
        "app": FAKE_FILES_APP.name,
        "x": _ON_SYSTEM_OVER_RENAME[0],
        "y": _ON_SYSTEM_OVER_RENAME[1],
    }
    session = "other" if off == "not read" else "s"
    named = cu_tools.control_at_point(args, session_key=session)
    assert (named is None) is bool(off) and bool(point_backend.asked) is not bool(off)
    if named is not None:
        snap = cache.held(cache.keys[0][1], session_key="s")
        assert (named.name, named.app) == ("System", FAKE_FILES_APP.name)
        assert named.readings == {card_control.reading_of(snap)}
        assert next(rec.title for rec in snap.elements if rec.index == named.at) == "System"
    if off == "expired":
        # The refusal of the click can still say how old its state is.
        assert cache.held(cache.keys[0][1], session_key="s") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends", ["rejected_once", "not sent", "raises", "never comes", "its engine is gone"]
)
async def test_a_card_that_leads_to_no_run_holds_nothing(tmp_path, ends):
    sends = {"not sent": False, "raises": RuntimeError("gone")}.get(ends, True)
    answer = ends if ends == "rejected_once" else "approved"
    held = []
    _meta, session = await _card(
        tmp_path,
        ARGS,
        prime=lambda session: _read(SEND, session=session),
        answer=answer,
        sends=sends,
        on_yes=lambda session: held.append(len(card_control._held[session])),
        after=lambda _slot, client: ends == "its engine is gone"
        and card_control.engine_gone(client),
    )
    assert held == ([] if answer == "rejected_once" else [1])
    # One that is still on its way when its turn ends stays known.
    assert len(card_control._held.get(session, ())) == (ends == "never comes")


@pytest.mark.asyncio
async def test_a_yes_that_cannot_be_kept_is_not_sent_and_the_agent_is_told(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(card_control, "MAX_WAITING", 0)
    steer = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_runner, "_steer_policy_notice", steer)
    sent, rows, rejected = [], [], []
    await _card(
        tmp_path,
        ARGS,
        prime=lambda session: _read(SEND, session=session),
        on_yes=sent.append,
        after=lambda slot, client: (
            rows.extend(m["content"] for m in slot.messages if m["role"] == "tool"),
            rejected.extend(call.args for call in client.reject_tool.await_args_list),
        ),
    )
    assert sent == [] and rejected == [("req-1",)]
    assert len(rows) == 1 and rows[0].endswith(computer_card.NO_ROOM)
    assert steer.await_args.kwargs["cause"] == "answer_failed", "the person said yes"


@pytest.mark.asyncio
async def test_the_recovery_of_a_yes_that_cannot_be_kept_blames_no_policy(monkeypatch):
    """A notice that never arrived leaves the recovery to tell the agent, with the same cause."""
    import dashboard_approval_helpers as h

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.state import build_refusal_recovery_prompt

    monkeypatch.setattr(chat_runner, "_steer_policy_notice", AsyncMock(return_value=False))
    turn = SimpleNamespace(
        client=AsyncMock(),
        state=Mock(),
        slot=h._make_slot(),
        session_key="s",
        _refusal_notices=[],
        _refusal_reasons=[],
        _refusal_causes={},
    )
    await chat_runner._refuse_overridden_call(
        turn, _event(h, ARGS), computer_card.NO_ROOM, why="approval_not_kept"
    )
    told = build_refusal_recovery_prompt(turn._refusal_reasons, causes=turn._refusal_causes)
    assert computer_card.NO_ROOM in told and "not judged by a safety policy" in told


def test_a_late_yes_never_presses_anything():
    """No yes is kept for a click past its card's own wait: the call has no key to keep it by.
    A chat asks for one with ``call_key``, a routine and a sub-agent with ``agents_call_key``."""
    from kiro_crew.dashboard import deferred_approvals

    event = SimpleNamespace(
        raw_tool_params=ARGS,
        raw_params_trusted=True,
        tool_input=json.dumps(ARGS),
        mcp_server_name="kirocrew-computer",
        tool_name=CLICK,
        harness_tool_id="",
        deepseek_tool_name="",
        asking_session="dashboard:chat-1",
        session_cwd="",
        child_calls_marked=True,
    )
    keys = deferred_approvals.call_key, lambda e: deferred_approvals.agents_call_key(e, None)
    assert [key(event) for key in keys] == ["", ""]
    event.mcp_server_name, event.tool_name = "kirocrew-core", "memory_recall"
    assert all(key(event) for key in keys)
