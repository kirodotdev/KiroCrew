"""A chat's browser window stays as long as its chat; one that nobody uses makes room.

``browser_windows.make_room``: past the window cap, and while memory is short, one window goes.
First one the person closed, then the longest unused one that nothing went into, and only then
one whose pages show nothing unsent. Never one that is in use, watched or playing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import windows
from kiro_crew.dashboard.handlers import browser_live, browser_windows
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

pytestmark = pytest.mark.asyncio
_LIMITS = windows.limits


CLOSE_WINDOW = browser_windows.close_window


class _Relay:
    closed = False
    headless = True

    def __init__(self) -> None:
        self.tabs = ["a", "b", "c", "d"]
        #: tab -> what its page answers: an exception is no answer, a call is made as it is asked.
        self.playing: dict[str, Any] = {}
        self.unsent: dict[str, Any] = {}
        #: tab -> whether a person put something in.
        self.notes: dict[str, bool] = {}
        #: The tabs whose pages were asked what they hold.
        self.looked: list[str] = []

    def agent_targets(self) -> list[str]:
        return self.tabs

    async def send(self, _method: str, _params: dict[str, Any]) -> dict[str, Any]:
        return {}

    def opener_of(self, target: str) -> str | None:
        return "b" if target == "popup" else None

    def note_input(self, targets: set[str], person: bool = False) -> None:
        self.notes |= dict.fromkeys(targets, person)

    def noted(self, target: str, person: bool = False) -> bool:
        return self.notes.get(target) is True if person else target in self.notes

    async def media_playing(self, target: str) -> bool:
        return self._says(self.playing.get(target, False))

    async def holds_unsent(self, target: str) -> bool:
        self.looked.append(target)
        return self._says(self.unsent.get(target, False))

    @staticmethod
    def _says(answer: Any) -> bool:
        if isinstance(answer, Exception):
            raise answer
        return bool(answer() if callable(answer) else answer)


@pytest.fixture()
def relay(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Relay]:
    hub_mod.reset_live_hub()
    relay = _Relay()

    async def _close(key: str, *, unless: Any, keep_others: bool) -> bool:
        assert keep_others is not relay.headless
        if await unless():
            return False
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(browser_windows, "_RELIEVED_AT", [])
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: False)
    monkeypatch.setattr(windows, "limits", lambda: (3, 0.0))
    yield relay
    hub_mod.reset_live_hub()


async def _open(relay: Any, **idle: float) -> None:
    """Windows whose chats' turns are over, each unused for so many seconds."""
    hub, now = hub_mod.get_live_hub(), asyncio.get_running_loop().time()
    for key, seconds in idle.items():
        assert await windows.admit(key, relay, now, 16) is None
        hub.turn_started(key, "t")
        hub.bind_target(key, key)
        hub.turn_ended(key)
        windows._OPEN[key].last_used -= seconds


def _memory(monkeypatch: pytest.MonkeyPatch, short: list[Any]) -> list[int]:
    """The default limit, and memory that is short for as long as *short* holds something. An op
    that waits looks again at once. What comes back grows with every question."""
    asked: list[int] = []

    def ask() -> bool:
        asked.append(1)
        return bool(short)

    monkeypatch.setattr(windows, "ROOM_LOOK_S", 0.01)  # flake-ok: how soon it looks again
    monkeypatch.setattr(browser_windows, "_memory_short", ask)
    monkeypatch.setattr(windows, "limits", lambda: (12, 0.0))
    return asked


async def _enter(relay: Any, key: str = "new") -> dict[str, Any] | None:
    busy = await browser_windows.enter(key, SimpleNamespace(relay=relay))
    if busy is None:
        browser_windows.leave(key, relay)
    return busy


async def test_the_longest_unused_window_gives_its_place_at_once(relay: _Relay) -> None:
    await _open(relay, a=100.0, b=5000.0, c=10.0)
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["a", "c", "new"]


def _page(target: str, context: str = "ctx-b", kind: str = "page") -> dict[str, Any]:
    return {"targetId": target, "browserContextId": context, "type": kind}


@pytest.mark.parametrize(
    ("on_screen", "tabs", "stays"),
    [
        (False, [_page("theirs")], False),
        (True, [_page("theirs")], True),
        (True, None, True),  # nobody can say
        (True, [_page("theirs", "ctx-c"), _page("w", kind="worker"), _page("b")], False),
    ],
)
async def test_a_chats_own_context_goes_unless_the_person_opened_a_tab_in_it(
    relay: _Relay,
    monkeypatch: pytest.MonkeyPatch,
    on_screen: bool,
    tabs: list[dict[str, Any]] | None,
    stays: bool,
) -> None:
    """Of a chat that browses apart from the others. Its own tab can still be in the list."""
    dropped: list[str] = []

    async def listed(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Target.getTargets"
        return {} if tabs is None else {"targetInfos": tabs}

    async def no_tab(_targets: set[str]) -> None:
        return None

    async def drop(key: str) -> None:
        dropped.append(key)

    monkeypatch.setattr(browser_windows, "close_window", CLOSE_WINDOW)
    monkeypatch.setattr(browser_windows, "running_supervisor", lambda: None)
    monkeypatch.setattr(relay, "close_agent_targets", no_tab, raising=False)
    monkeypatch.setattr(relay, "dispose_session_context", drop, raising=False)
    monkeypatch.setattr(relay, "session_context", lambda key: f"ctx-{key}", raising=False)
    monkeypatch.setattr(relay, "send", listed)
    relay.headless = not on_screen
    await _open(relay, a=100.0, b=5000.0, c=10.0)
    relay.tabs.remove("b")
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["a", "c", "new"]
    assert dropped == ([] if stays else ["b"])


async def test_below_the_cap_nothing_closes_however_long_it_is_unused(relay: _Relay) -> None:
    await _open(relay, a=9e6, b=9e6)
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["a", "b", "new"]


def _working(hub: Any, _relay: _Relay) -> None:
    hub.turn_started("b", "t2")


def _held(hub: Any, _relay: _Relay) -> None:
    sess = hub.get("b")
    sess.lock.claim(hub_mod.USER)
    sess.claim_turn, sess.seen_at = sess.turn_id, hub._clock()  # their card is open


def _asking(hub: Any, _relay: _Relay) -> None:
    hub.get("b").ask = SimpleNamespace(outcome="")


def _watched(hub: Any, _relay: _Relay) -> None:
    hub.get("b").stream = object()


def _watched_again(hub: Any, _relay: _Relay) -> None:
    windows._OPEN["b"].last_used -= browser_windows.KEEP_S
    hub.get("b").stream, hub.get("b").seen_at = object(), hub._clock()


def _watched_in_a_long_turn(hub: Any, _relay: _Relay) -> None:
    hub.turn_started("b", "t2")
    windows._OPEN["b"].last_used -= browser_windows.ACTIVE_S
    hub.get("b").stream = object()


def _step_card(hub: Any, _relay: _Relay) -> None:
    hub.get("b").cards.add(object())


def _can_be_asked_again(hub: Any, _relay: _Relay) -> None:
    hub.get("b").ask_lapsed = {"id": "a1", "kind": "otp"}


def _plays(_hub: Any, relay: _Relay) -> None:
    relay.playing["b"] = True


def _plays_for_hours(_hub: Any, relay: _Relay) -> None:
    windows._OPEN["b"].last_used -= browser_windows.KEEP_S
    relay.playing["b"] = True


def _goes_on_by_itself(hub: Any, _relay: _Relay) -> None:
    hub.get("b").owed = object()


def _went_on_with_no_step_yet(hub: Any, _relay: _Relay) -> None:
    hub.keep("b", 60)


def _used_by_the_person(_hub: Any, relay: _Relay) -> None:
    relay.notes["b"] = True


def _used_by_the_person_while_it_was_judged(_hub: Any, relay: _Relay) -> None:
    relay.playing["b"] = lambda: relay.notes.update(b=True)


def _gives_no_answer_of_its_sound(_hub: Any, relay: _Relay) -> None:
    relay.playing["b"] = RuntimeError("the page is busy")


NEEDED = [
    _working,
    _held,
    _asking,
    _step_card,
    _can_be_asked_again,
    _watched,
    _watched_again,
    _watched_in_a_long_turn,
    _plays,
    _plays_for_hours,
    _goes_on_by_itself,
    _went_on_with_no_step_yet,
    _used_by_the_person,
    _used_by_the_person_while_it_was_judged,
    _gives_no_answer_of_its_sound,
]


@pytest.mark.parametrize("noted", [False, True])
@pytest.mark.parametrize("state", NEEDED)
async def test_a_window_somebody_needs_stays_and_the_next_one_goes(
    relay: _Relay, state: Any, noted: bool
) -> None:
    """In both steps: with no window noted, and with each one."""
    await _open(relay, a=100.0, b=600.0, c=10.0)
    if noted:
        relay.note_input({"a", "b", "c"})
    state(hub_mod.get_live_hub(), relay)
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["b", "c", "new"]
    hub_mod.get_live_hub().get("b").stream = None


async def test_a_window_that_nothing_went_into_goes_first_and_no_page_is_looked_at(
    relay: _Relay,
) -> None:
    await _open(relay, a=100.0, b=9000.0, c=10.0)
    relay.note_input({"b"})
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["b", "c", "new"] and relay.looked == []


def _unsent(relay: _Relay) -> None:
    relay.unsent["b"] = True


def _unsent_in_its_popup(relay: _Relay) -> None:
    relay.tabs.append("popup")  # opened since the last op, so no chat lists it yet
    relay.unsent["popup"] = True


def _does_not_answer(relay: _Relay) -> None:
    relay.unsent["b"] = RuntimeError("the page is busy")


@pytest.mark.parametrize("page", [_unsent, _unsent_in_its_popup, _does_not_answer])
async def test_when_each_has_a_note_the_longest_unused_that_shows_nothing_unsent_goes(
    relay: _Relay, page: Any
) -> None:
    await _open(relay, a=100.0, b=9000.0, c=10.0)
    relay.note_input({"a", "b", "c"})
    page(relay)
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["b", "c", "new"]
    assert {"a", "b"} <= set(relay.looked) and "c" not in relay.looked


#: Unused for longer than a window on the person's own screen has to be.
LONG = browser_windows.ACTIVE_S + 60


@pytest.mark.parametrize("for_a_chat", [True, False])
async def test_on_the_persons_own_screen_too_the_oldest_window_that_was_only_read_goes(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, for_a_chat: bool
) -> None:
    """For another chat's place, and for memory."""
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.0))
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: not for_a_chat)
    relay.headless = False
    await _open(relay, a=LONG, b=LONG + 3600, c=LONG + 60, d=LONG + 90)
    if for_a_chat:
        assert await _enter(relay) is None
    else:
        await browser_windows._relieve(relay)
    assert windows.open_keys(relay) == ["a", "c", "d"] + ["new"] * for_a_chat


@pytest.mark.parametrize("noted", [False, True])
@pytest.mark.parametrize("unsent", [False, True])
async def test_on_the_persons_own_screen_none_goes_that_holds_text_or_had_a_step_just_now(
    relay: _Relay, unsent: bool, noted: bool
) -> None:
    """A person can type there, and no note tells of it."""
    relay.headless = False
    unused = LONG + 3600 if unsent else browser_windows.ACTIVE_S - 60
    await _open(relay, **dict.fromkeys(relay.tabs, unused))
    relay.unsent = dict.fromkeys(relay.tabs, unsent)
    if noted:
        relay.note_input(set(relay.tabs))
    assert await browser_windows.make_room(relay) is False
    assert windows.open_keys(relay) == relay.tabs


@pytest.mark.parametrize("state", [state for state in NEEDED if state is not _working])
async def test_on_the_persons_own_screen_too_a_window_somebody_needs_stays(
    relay: _Relay, state: Any
) -> None:
    relay.headless = False
    await _open(relay, a=LONG, b=LONG + 60)
    state(hub_mod.get_live_hub(), relay)
    assert await browser_windows.make_room(relay) is True
    assert windows.open_keys(relay) == ["b"]
    hub_mod.get_live_hub().get("b").stream = None


@pytest.mark.parametrize("for_a_chat", [True, False])
@pytest.mark.parametrize("headless", [True, False])
async def test_a_window_the_person_closed_gives_its_place_before_every_other(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, headless: bool, for_a_chat: bool
) -> None:
    """No tab of it is left, so nothing of it can be lost: on their own screen too. What its chat
    still runs for it goes with it when memory is short."""
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: not for_a_chat)
    relay.headless = headless
    await _open(relay, a=100.0, b=9000.0, c=10.0 if for_a_chat else LONG)
    hub_mod.get_live_hub().turn_started("c", "t2")
    relay.tabs.remove("c")
    if for_a_chat:
        assert await _enter(relay) is None
    else:
        await browser_windows._relieve(relay)
    assert windows.open_keys(relay) == ["a", "b"] + ["new"] * for_a_chat


@pytest.mark.parametrize("goes_on", [False, True])
async def test_the_look_for_a_place_ends_no_takeover_of_another_chat(
    relay: _Relay, goes_on: bool
) -> None:
    """At work in the browser's own window, with the card quiet, they give no sign here."""
    await _open(relay, a=100.0, b=600.0, c=10.0)
    hub = hub_mod.get_live_hub()
    sess = hub.get("b")
    assert sess is not None
    sess.lock.claim(hub_mod.USER)
    sess.seen_at = hub._clock() - hub_mod.TAKEOVER_IDLE_S - 1
    sess.owed = owed = object() if goes_on else None
    assert await _enter(relay) is None
    assert sess.lock.held() and sess.owed is owed
    assert windows.open_keys(relay) == ["b", "c", "new"]


@pytest.mark.parametrize("on_screen", [False, True])
async def test_with_every_window_needed_the_op_waits_and_says_what_the_person_can_do(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, on_screen: bool
) -> None:
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.01)  # flake-ok: none is ever freed
    relay.headless = not on_screen
    chats = {"chat-one": 100.0, "chat-two": 5000.0, "chat-three": 10.0}
    relay.tabs = list(chats)
    await _open(relay, **chats)
    relay.note_input(set(chats))
    relay.unsent = dict.fromkeys(chats, True)
    busy = await _enter(relay)
    assert windows.open_keys(relay) == list(chats)
    assert busy is not None and busy["code"] == "browser_busy"
    text = busy["error"]
    assert text.startswith("3 chat windows are open, the most that browser.windows.max_open")
    assert "chat-" not in text, "the model of the chat that asked reads it"
    assert "short of memory" not in text
    assert "`kirocrew config set browser.windows.max_open <number>`" in text
    if on_screen:
        assert "All 3 are on the user's own screen" in text and "the last 15 minutes" in text
        assert "closing a chat that is done browsing, or every window of it, can free" in text
    else:
        assert "All 3 are in use or may hold something that was not sent yet" in text
        assert "sending it can free a place, and so can closing one of those chats" in text


@pytest.mark.parametrize("on_screen", [False, True])
@pytest.mark.parametrize(
    ("limit", "opened", "goes", "let_in"),
    [
        (12, 3, False, True),  # four always
        (12, 4, False, False),
        (12, 4, True, True),  # one for one
        (12, 6, False, False),  # those that are open stay
        (12, 12, False, False),
        (10, 6, False, True),  # the owner's own number, whatever the memory
    ],
)
async def test_while_memory_is_short_the_default_adds_no_window_past_four(
    relay: _Relay,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    opened: int,
    goes: bool,
    let_in: bool,
    on_screen: bool,
) -> None:
    async def _refused() -> dict[str, Any] | None:
        with monkeypatch.context() as m:
            m.setattr(browser_windows, "LOCK_WAIT_S", 0.01)  # flake-ok: none is ever freed
            return await _enter(relay)

    short = [True]
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: bool(short))
    monkeypatch.setattr(windows, "limits", lambda: (limit, 0.0))
    relay.headless = not on_screen
    relay.tabs = [f"w{n}" for n in range(opened)]
    await _open(relay, **dict.fromkeys(relay.tabs, browser_windows.ACTIVE_S + 60))
    if not goes:
        relay.note_input(set(relay.tabs), person=True)
    busy = await (_enter(relay) if let_in else _refused())
    assert (busy is None) is let_in
    assert len(windows.open_keys(relay)) == opened + (let_in and not goes)
    if busy is not None:
        assert busy["code"] == "browser_busy" and "short of memory" in busy["error"]
        assert ("max_open" in busy["error"]) is (opened == limit), "the limit is in the way"
        assert "room as soon as fewer than 4 are left" in busy["error"]
        assert ("or memory comes free" in busy["error"]) is (opened < limit)
        # A chat that has a window goes on in it.
        assert await _enter(relay, "w0") is None
        # What the answer says can free a place does.
        if on_screen:
            # What ``tabs new`` opens is a second window of the chat.
            hub_mod.get_live_hub().add_target("w1", "w1-new")
            relay.note_input({"w1-new"}, person=True)
            relay.tabs[1] = "w1-new"
            assert await _refused() is not None, "one of its two windows is still there"
            relay.tabs.remove("w1-new")
            assert await _enter(relay) is None
            return
        for n in range(1, opened - 3):
            windows.closed(f"w{n}")
            assert await _refused() is not None
        short.clear()
        assert await _enter(relay, "other") is None, "memory is back"
        windows.closed("other")
        short.append(True)
        windows.closed("w0")
        assert await _enter(relay) is None, "three were left"


@pytest.mark.parametrize("plays", [True, False])
@pytest.mark.parametrize("for_a_chat", [True, False])
async def test_memory_that_comes_back_while_a_page_is_asked_closes_nothing_and_ends_the_search(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, for_a_chat: bool, plays: bool
) -> None:
    short = [True]
    asked: list[int] = []

    def answer() -> bool:
        asked.append(1)
        short.clear()
        return plays

    monkeypatch.setattr(windows, "ROOM_LOOK_S", 0.01)  # flake-ok: how soon it looks again
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: bool(short))
    monkeypatch.setattr(windows, "limits", lambda: (12, 0.0))
    await _open(relay, **dict.fromkeys(relay.tabs, 9999.0))
    relay.playing = dict.fromkeys(relay.tabs, answer)
    if for_a_chat:
        assert await _enter(relay) is None
    else:
        await browser_windows._relieve(relay)
    assert len(asked) == 1, "the other pages are not waited for"
    assert len(windows.open_keys(relay)) == 4 + for_a_chat


async def test_a_window_lost_with_its_browser_is_held_to_the_memory_again(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The op had one when it came. While it waited for its chat's own op the browser went away,
    and four other chats opened theirs on the next one."""
    monkeypatch.setattr(windows, "limits", lambda: (12, 0.0))
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: True)
    await _open(relay, a=400.0, b=300.0, c=200.0, d=100.0, new=0.0)
    lock = windows.window_lock("new")
    async with lock:
        waiting = asyncio.ensure_future(_enter(relay))
        await async_wait_until(lambda: lock.users > 1)
        windows.closed("new")
    assert await waiting is None
    assert windows.open_keys(relay) == ["b", "c", "d", "new"], "one for one"


async def test_an_op_that_starts_while_the_memory_is_asked_is_not_waited_for(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _open(relay, a=100.0, b=9000.0, c=10.0)
    lock = windows.window_lock("b")
    loop = asyncio.get_running_loop()

    async def op() -> None:
        await lock.acquire()

    def short() -> bool:
        if not lock.locked():
            asyncio.run_coroutine_threadsafe(op(), loop).result(default_timeout())
        return True

    monkeypatch.setattr(browser_windows, "_memory_short", short)
    try:
        search = browser_windows.make_room(relay, short=True)
        assert await finished(search, "the search for a window to close") is True
        assert windows.open_keys(relay) == ["b", "c"]
    finally:
        lock.release()


async def test_a_browser_that_starts_again_while_the_op_waits_has_four_windows_at_most_too(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six were open in the one before, so the op must not become the fifth of this one."""
    short = [True]
    asked = _memory(monkeypatch, short)
    relay.tabs = [f"w{n}" for n in range(6)]
    await _open(relay, **dict.fromkeys(relay.tabs, 100.0))
    relay.note_input(set(relay.tabs), person=True)
    browser = SimpleNamespace(relay=relay)
    waiting = asyncio.ensure_future(browser_windows.enter("new", browser))
    await async_wait_until(lambda: waiting.done() or bool(windows._WAITERS))
    browser.relay = after = _Relay()
    after.note_input(set(after.tabs), person=True)
    await _open(after, **dict.fromkeys(after.tabs, 100.0))
    asked.clear()
    # One look at the windows asks once for each of them and each of the three steps.
    await async_wait_until(lambda: waiting.done() or len(asked) > 2 * 3 * 4)
    assert windows.open_keys(after) == ["a", "b", "c", "d"] and not waiting.done()
    short.clear()
    assert await finished(waiting, "the op, now that memory is back") is None
    browser_windows.leave("new", after)
    assert windows.open_keys(after) == ["a", "b", "c", "d", "new"]


async def test_memory_that_gets_short_while_the_op_waits_holds_it_to_four_too(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twelve were open when it came, all needed. Then one of those chats ends."""
    short: list[bool] = []
    asked = _memory(monkeypatch, short)
    relay.tabs = [f"w{n}" for n in range(12)]
    await _open(relay, **dict.fromkeys(relay.tabs, 100.0))
    relay.note_input(set(relay.tabs), person=True)
    waiting = asyncio.ensure_future(_enter(relay))
    await async_wait_until(lambda: waiting.done() or bool(windows._WAITERS))
    short.append(True)
    windows.closed("w0")
    asked.clear()
    # Two looks at the windows, as above.
    await async_wait_until(lambda: waiting.done() or len(asked) > 2 * 3 * 11)
    assert windows.open_keys(relay) == relay.tabs[1:] and not waiting.done()
    short.clear()
    assert await finished(waiting, "the op, now that memory is back") is None
    assert windows.open_keys(relay) == [*relay.tabs[1:], "new"]


async def test_memory_that_gets_short_while_a_page_is_asked_takes_no_place_away(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window went for the op when twelve were allowed, so the op has that place."""
    short: list[bool] = []
    _memory(monkeypatch, short)
    relay.tabs = [f"w{n}" for n in range(12)]
    await _open(relay, **dict.fromkeys(relay.tabs, 100.0))
    relay.playing = dict.fromkeys(relay.tabs, lambda: short.append(True))
    assert await _enter(relay) is None
    assert short and len(windows.open_keys(relay)) == 12


async def test_chats_that_come_before_the_browser_is_up_are_held_to_the_memory_too(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.01)  # flake-ok: none is ever freed
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: True)
    monkeypatch.setattr(windows, "limits", lambda: (12, 0.0))
    assert [await _enter(None, key) is None for key in "abcde"] == [True] * 4 + [False]


async def test_memory_that_comes_back_while_the_op_waits_lets_it_in(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = [True, True]  # as the op comes, and the first time it looks again
    monkeypatch.setattr(windows, "ROOM_LOOK_S", 0.01)  # flake-ok: how soon it looks again
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: bool(short) and short.pop())
    monkeypatch.setattr(windows, "limits", lambda: (12, 0.0))
    relay.tabs = [f"w{n}" for n in range(4)]
    await _open(relay, **dict.fromkeys(relay.tabs, 100.0))
    relay.note_input(set(relay.tabs), person=True)
    assert await _enter(relay) is None
    assert len(windows.open_keys(relay)) == 5 and not short


async def test_a_turn_that_ends_while_the_op_waits_lets_it_in(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows, "ROOM_LOOK_S", 0.001)  # flake-ok: a poll interval, not a bound
    await _open(relay, a=100.0, b=600.0, c=10.0)
    hub = hub_mod.get_live_hub()
    for key in "abc":
        hub.turn_started(key, "t2")
    waiting = asyncio.ensure_future(_enter(relay))
    await async_wait_until(lambda: windows._WAITERS or waiting.done())
    hub.turn_ended("c")
    assert await waiting is None
    assert windows.open_keys(relay) == ["a", "b", "new"]


@pytest.mark.parametrize("change", ["waiting op", "view", "tab"])
async def test_a_window_somebody_took_while_it_was_judged_is_kept(
    relay: _Relay, change: str
) -> None:
    await _open(relay, a=100.0, b=5000.0, c=10.0)
    hub = hub_mod.get_live_hub()
    changes = {
        "waiting op": lambda: setattr(windows.window_lock("b"), "users", 2),
        "view": lambda: setattr(hub.get("b"), "stream", object()),
        "tab": lambda: hub.add_target("b", "popup"),
    }
    relay.playing["b"] = lambda: changes[change]()
    assert await browser_windows.make_room(relay) is True
    assert windows.open_keys(relay) == ["b", "c"]
    hub.get("b").stream = None  # type: ignore[union-attr]
    windows.window_lock("b").users = 0


async def test_one_window_goes_for_two_calls_of_one_new_chat(relay: _Relay) -> None:
    await _open(relay, a=100.0, b=5000.0, c=10.0)
    assert await asyncio.gather(_enter(relay), _enter(relay)) == [None, None]
    assert windows.open_keys(relay) == ["a", "c", "new"]


async def test_none_goes_once_another_one_closed_by_itself(relay: _Relay) -> None:
    await _open(relay, a=100.0, b=5000.0, c=10.0)
    relay.playing["b"] = lambda: windows.closed("c")  # its chat ended while the page was asked
    assert await _enter(relay) is None
    assert windows.open_keys(relay) == ["a", "b", "new"]


async def test_nothing_closes_for_an_op_whose_time_is_over(relay: _Relay) -> None:
    await _open(relay, a=100.0)
    now = asyncio.get_running_loop().time()
    assert await browser_windows.make_room(relay, deadline=now) is False  # flake-ok: over already
    assert windows.open_keys(relay) == ["a"]


async def test_short_memory_closes_one_long_unused_window_a_minute(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _open(relay, a=browser_windows.ACTIVE_S + 60, b=browser_windows.ACTIVE_S + 90, c=60.0)
    await browser_windows._close_if_short("a")
    assert windows.open_keys(relay) == ["a", "b", "c"], "memory is fine"
    monkeypatch.setattr(browser_windows, "_memory_short", lambda: True)
    browser_windows._RELIEVED_AT.clear()
    # Two windows look at the same moment: one closes.
    await asyncio.gather(browser_windows._close_if_short("a"), browser_windows._close_if_short("c"))
    assert windows.open_keys(relay) == ["a", "c"]
    assert windows._OPEN["a"].idle is not None, "the look goes on"
    windows._OPEN["a"].idle.cancel()
    windows._OPEN["a"].idle = None
    relay.closed = True
    await browser_windows._close_if_short("a")
    assert windows._OPEN["a"].idle is None, "not for a browser that is gone"
    relay.closed = False
    browser_windows._RELIEVED_AT.clear()
    await browser_windows._relieve(relay)
    browser_windows._RELIEVED_AT.clear()
    await browser_windows._relieve(relay)
    assert windows.open_keys(relay) == ["c"], "one used a minute ago stays"


async def test_the_memory_question_is_the_kernels_on_a_mac_and_the_posture_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import resource_status as rs

    level: int | None = 2
    posture = rs.POSTURE_CRITICAL
    monkeypatch.setattr(rs, "read_memory_pressure_level", lambda: level)
    monkeypatch.setattr(rs, "probe", lambda: SimpleNamespace(posture=posture))
    assert browser_windows._memory_short() is True
    level = 1
    assert browser_windows._memory_short() is False
    level = None
    assert browser_windows._memory_short() is True
    posture = rs.POSTURE_TIGHT
    assert browser_windows._memory_short() is False


@pytest.mark.parametrize(("minutes", "timer"), [(None, 60.0), (7, 420.0)])
async def test_only_the_owners_own_time_closes_a_window_by_the_clock(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, minutes: int | None, timer: float
) -> None:
    from kiro_crew.config.sections_browser import BrowserWindowsConfig

    monkeypatch.setattr(windows, "limits", _LIMITS)
    config = SimpleNamespace(
        browser=SimpleNamespace(windows=BrowserWindowsConfig.from_raw({"idle_minutes": minutes}))
    )
    monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", lambda: config)
    assert windows.limits() == (12, (minutes or 0) * 60.0)
    armed: list[tuple[float, Any]] = []
    monkeypatch.setattr(windows, "arm_idle", lambda _key, s, then: armed.append((s, then)))
    assert await _enter(relay) is None
    closes = browser_windows._close_idle if minutes else browser_windows._close_if_short
    assert armed == [(timer, closes)]
    # An owner who sets it while the window is unused: it counts from the last op.
    windows._OPEN["new"].last_used -= 60
    await browser_windows._close_if_short("new")
    assert armed[-1] == (pytest.approx(timer - 60 if minutes else timer, abs=30), closes)


async def test_a_takeover_that_ends_is_noted_as_the_persons(relay: _Relay) -> None:
    hub = hub_mod.get_live_hub()
    await _open(relay, a=100.0)
    sess = hub.get("a")
    assert sess is not None
    sess.bound_relay = relay
    hub.note_input("a")
    assert relay.notes == {"a": False}, "the agent's"
    await hub.release("a")
    assert relay.notes == {"a": False}, "nobody held it"
    sess.lock.claim(hub_mod.USER)
    await hub.release("a")
    assert relay.notes == {"a": True}
    # A turn that ends with nobody at it says nothing of a person either.
    relay.notes.clear()
    hub.turn_started("a", "t2")
    hub.turn_ended("a")
    assert relay.notes == {}


@pytest.mark.parametrize(
    ("name", "old", "other"), [("idle_minutes", 15, 30), ("max_open", 4, 6), ("max_open", 4, 3)]
)
def test_the_stored_default_goes_once_and_an_owners_number_stays(
    name: str, old: int, other: int
) -> None:
    """A whole-config save of an earlier build wrote both for everybody."""
    from kiro_crew.config import superseded_defaults as sd
    from kiro_crew.config.loader import KiroCrewConfig

    key = f"browser.windows.{name}"

    def _goes(value: Any, stamp: str = "0.18.0", **ledger: Any) -> bool:
        stored = {"max_open": 9, "idle_minutes": None, name: value}
        base = {"browser": {"windows": stored}, "meta": {"lastTouchedVersion": stamp}}
        rows = sd.auto_adoptable(base, **{"acked": {}, "adopted": {}, **ledger})
        assert [e.dotted_key for e in rows] in ([], [key])
        return bool(rows)

    assert _goes(old) and not _goes(other) and not _goes(None)
    # Main called itself 0.19.0 before the default moved, its own builds too.
    for stamp in ("0.19.0-nightly.20261203t120000", "0.19.0", "0.19.0.7"):
        assert _goes(old, stamp)
    # In a file a later build or a person wrote it is a choice.
    assert not any(_goes(old, stamp) for stamp in ("0.19.1rc1", "0.19.1", ""))
    # Written by the owner since, or set back after it went once.
    assert not _goes(old, acked={key: old}) and not _goes(old, adopted={key: old})
    # What is saved now: a build before it reads null as its own default.
    saved = KiroCrewConfig().to_dict()["browser"]["windows"]
    assert saved == {"max_open": 12, "idle_minutes": None}
