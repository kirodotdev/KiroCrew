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
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _enable
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401 -- fixture by name

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.computer_use import card_control, commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.live_source import driving
from kiro_crew.computer_use.types import (
    SNAPSHOT_TTL_SECS,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dashboard import computer_card
from kiro_crew.dashboard.chat_turn.queue_cycle import _end_computer_use_live_turn
from kiro_crew.providers import acp_lifecycle
from kiro_crew.session import SessionManager
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, finished

APP = AppRef(name="Messages", pid=7, bundle_id="com.apple.MobileSMS", window_id=1)
SEND = ElementRec(index=4, role="AXButton", title="Send")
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


def _walk(number: int) -> frozenset:
    return frozenset({("w", number)})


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
    card_control.hold("s", CLICK, args, frozenset({card_control.reading_of(asked)}))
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
    await async_wait_until(lambda: [one.readings for one in card_control._held["s"]] == left)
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
async def test_a_click_at_a_point_names_the_app_and_is_held_to_its_window_alone(tmp_path):
    held = []
    window = replace(APP, window_title="Trip to Lisbon")
    meta, session = await _card(
        tmp_path,
        {"app": "Lisbon", "x": 5, "y": 5},
        prime=lambda s: _read(SEND, app=window, session=s),
        on_yes=lambda s: held.extend(one.readings for one in card_control._held[s]),
    )
    assert (meta["computer_control"], meta["computer_app"]) == ("", "Messages")
    assert [dict(readings).keys() for readings in held] == [{window.window_key}]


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
    assert ("read again while this call waited" in text) is bool(meanwhile)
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
    assert [one.readings for one in card_control._held["s"]] == [_walk(1), *[None] * kept]
    card_control.engine_gone(client)
    assert [one.readings for one in card_control._held["s"]] == [_walk(1)]  # another engine's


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
    card_control.hold("s", CLICK, args, frozenset({card_control.reading_of(snap)}))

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
    card_control.hold("s", CLICK, args, named.readings)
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
    card_control.hold("s", CLICK, args, named.readings)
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
    card_control.hold("s", CLICK, args, frozenset({(asked_about, 0)}))
    _files("s")
    clicked, text = _click(fake_backend, args, "s")
    assert clicked is (asked == "this window")
    assert ("was not about this window" in text) is not clicked
    # That yes is used up: the next one was asked for with the window as it is now.
    assert _click(fake_backend, args, "s")[0]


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
    monkeypatch.setattr(card_control, "MAX_WAITING", 0)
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
