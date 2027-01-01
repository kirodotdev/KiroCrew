"""What the live voice does by itself: the real dispatcher, the real hold and a fake Mac that reacts.

Only the driver, the browser's door and the decision model are doubles.
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Iterator

import pytest
import pytest_asyncio
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import CALC, MAIL, NOTES, FakeMac, MacWithCursor, button

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import effect
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import structured
from kiro_crew.computer_use.backend import running_refusal
from kiro_crew.computer_use.desktop_agent import decide
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity, never
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.computer_use.desktop_agent.items import (
    Item,
    find,
    key_waits,
    of_window,
    return_waits,
    waits_for_a_click,
)
from kiro_crew.computer_use.structured import Row, Window
from kiro_crew.computer_use.types import AppRef, ComputerUseError, DriverResult
from kiro_crew.dashboard import live_voice_hands as mod
from kiro_crew.dashboard import live_voice_places as places
from kiro_crew.dashboard.desktop_queue import Line
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.decisions import gate
from kiro_crew.testing.fake_computer_use import FakeNode
from kiro_crew.testing.wait import async_wait_until

HUNG_SECS = 30.0
CHROME = AppRef("Google Chrome", 700, "com.google.Chrome", window_id=7)


class _Mac(MacWithCursor):
    """The fake Mac with an app in front, which a person can ask to see another one in."""

    front = NOTES

    def __init__(self) -> None:
        #: Each key, and the title of the element it went to.
        self.keys: list[tuple[str, str]] = []
        #: How far a step came in the driver.
        self.reached: list[str] = []
        #: Runs while an app is looked for by its name.
        self.looks: "Callable[[], None]" = lambda: None
        #: Whether a window is too large to be read whole.
        self.cut = False
        #: Whether no window can be read any more once one was scrolled, and that it was.
        self.goes_blind = self.blind = False
        super().__init__()
        self.at_gate = lambda: self.reached.append("at gate")

    def bring_forward(self, app: AppRef) -> DriverResult:
        self.calls.append(("bring_forward", {"app": app.name}))
        self.front = app
        return DriverResult(ok=True, text="in front now", app=app, took_focus=True)

    def press_key(self, app: AppRef, rec: Any, key: str, *, budget: Any = None) -> DriverResult:
        self.keys.append((rec.title if rec is not None else "", key))
        return super().press_key(app, rec, key, budget=budget)

    def resolve_app(self, *args: Any, **more: Any) -> AppRef:
        self.looks()
        return super().resolve_app(*args, **more)

    def scroll(self, *args: Any, **more: Any) -> DriverResult:
        result = super().scroll(*args, **more)
        self.blind = self.goes_blind
        return result

    def snapshot(self, *args: Any, **more: Any) -> Any:
        if self.blind:
            raise ComputerUseError("that window can not be read")
        result = super().snapshot(*args, **more)
        if (snap := result.snapshot) is None:
            return result
        at = self.cursor(snap.app.key) if "span" in self.tells else None
        cut = snap.truncated or self.cut
        return replace(result, snapshot=replace(snap, truncated=cut, caret=at and at[1:]))

    def show_in(self, app: AppRef, *children: FakeNode) -> None:
        self.own[app.key] = FakeNode(role="AXWindow", title=app.window_title, children=children)
        self.cursors.pop(app.key, None)
        self.show()


@pytest.fixture
def mac(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Mac]:
    (home / "computer_use.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
    backend = _Mac()
    backend.apps = (CALC, NOTES, MAIL)
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    monkeypatch.setattr(cu_backend, "_shared_backend", backend)
    monkeypatch.setattr("kiro_crew.computer_use.tools.POST_ACTION_SETTLE_SECS", 0.0)
    monkeypatch.setattr(mod, "LATE_SECS", 0.0)
    monkeypatch.setattr(mod.apps, "_installed", lambda _ids: (("Sheets", ""), ("Passwords", "")))

    def in_front() -> panel.FrontApp:
        app = backend.front
        return panel.FrontApp(app.name, app.bundle_id, app.window_title, app.pid, app.window_id)

    monkeypatch.setattr(panel, "read_front_app", in_front)
    yield backend
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    fresh = Hold(idle_reader=lambda _t: 3600.0, frontmost=lambda _p: False)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    identity.install_lookups(slot_origin=lambda _key: "", parent_of=lambda _key: "")
    yield fresh
    fresh.reset()
    identity.clear_lookups()


class _Hands(mod.Hands):
    """As a model calls it, which says of each press whether it is final."""

    async def call(self, name: str, arguments: Any, heard: str, wish: Any = None) -> dict[str, Any]:
        said = {"final": False} if name in ("press", "choose") else {}
        return await super().call(name, {**said, **arguments}, heard, wish)


class _Voice:
    """One voice with its hands. ``says`` begins a new wish, in the words ``heard``."""

    allowed, heard = True, ""

    def __init__(self, hold: Hold) -> None:
        self.agent = SimpleNamespace(hold=hold, state=None, asked_at=-math.inf)
        self.agent.line = Line(self.agent)
        self.hands = _Hands(self.agent, self._admitted)

    async def _admitted(self) -> bool:
        return self.allowed

    async def says(self, *steps: "tuple[str, dict[str, Any]]") -> "list[dict[str, Any]]":
        self.hands.person_speaks()
        return [await self.hands.call(name, arguments, self.heard) for name, arguments in steps]


@pytest_asyncio.fixture
async def voice(mac: _Mac, held: Hold) -> AsyncIterator[_Voice]:
    voice = _Voice(held)
    yield voice
    voice.hands.close()


def _acts(mac: _Mac) -> "list[str]":
    return [name for name, _args in mac.acts()]


# ── the run ──


@pytest.mark.asyncio
async def test_a_step_runs_with_no_chat_and_the_panel_shows_where(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    seen: list[str] = []
    held.set_listener(lambda run: seen.append(f"{run.state} {run.target_app}"))
    (did,) = await voice.says(("press", {"target": "New Note"}))
    assert did["did"] == 'pressed button "New Note"' and _acts(mac) == ["click"]
    assert "running Notes" in seen, "the panel reads Working in Notes from this"
    assert held.snapshot().session_key == voice.hands.key
    await async_wait_until(lambda: held.snapshot().state == hold_mod.RUN_IDLE)


@pytest.mark.asyncio
async def test_a_stop_since_they_began_to_speak_wins(voice: _Voice, mac: _Mac, held: Hold) -> None:
    voice.hands.person_speaks()
    held.stop()
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert "stopped" in answer["error"] and _acts(mac) == []
    (did,) = await voice.says(("press", {"target": "New Note"}))
    assert "did" in did, "what they ask for after it is done"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["press", "scroll", "press_key", "type_text"])
async def test_no_step_acts_once_the_run_is_stopped_or_paused(
    voice: _Voice, mac: _Mac, held: Hold, name: str
) -> None:
    mac.body = "text"
    mac.show()
    arguments = {
        "press": {"target": "New Note"},
        "scroll": {"direction": "down"},
        "press_key": {"key": "escape"},
        "type_text": {"text": "more"},
    }[name]
    for end in (held.stop, held.pause):
        await voice.says(("press", {"target": "New Note"}))
        before = len(mac.calls)
        end()
        assert "error" in await voice.hands.call(name, arguments, "")
        changed = [call for call, _ in mac.calls[before:] if call not in _READS]
        assert changed == [], f"{name} reached the app"
        voice.hands._over(held.snapshot().run_id)
        assert not held.snapshot().turn_open


_READS = ("snapshot", "list_apps", "resolve_app", "frontmost")


@pytest.mark.asyncio
async def test_a_stop_during_a_step_is_at_once_and_needs_no_lock(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    halted: list[str] = []
    loop, over = asyncio.get_running_loop(), threading.Event()

    def halt() -> None:
        halted.append(voice.hands.halt())
        over.set()

    def before() -> None:
        loop.call_soon_threadsafe(halt)
        assert over.wait(HUNG_SECS)

    mac.before_act = before
    (answer,) = await voice.says(("press", {"target": "New Note"}))
    assert answer == {"stopped": True, "maybe_done": "press New Note"}
    assert halted == ["press New Note"] and held.snapshot().state == hold_mod.RUN_STOPPED
    assert voice.hands.halt() == "", "nothing is left to stop"
    await async_wait_until(lambda: "at gate" in mac.reached)
    assert _acts(mac) == [], "the driver asks once more right before it acts"


@pytest.mark.asyncio
async def test_a_chat_at_work_in_the_apps_keeps_its_run(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    run = held.start_run("dashboard:chat-1")
    (answer,) = await voice.says(("press", {"target": "New Note"}))
    assert "a task works in the apps now" in answer["error"] and _acts(mac) == []
    assert held.snapshot() == run


@pytest.mark.asyncio
async def test_the_voices_key_is_held_also_when_another_run_took_over(
    mac: _Mac, held: Hold
) -> None:
    """Without this a key that names no chat would act under no hold at all."""
    from kiro_crew.computer_use import structured

    key = f"{identity.VOICE_PREFIX}{32 * 'a'}"
    held.start_run("dashboard:chat-1")
    for tool in ("computer_scroll", "computer_press_key", "computer_click"):
        args = {"app": "Notes", "element_index": 1, "direction": "down", "key": "escape"}
        names = {"computer_scroll": ("app", "element_index", "direction")}
        names["computer_press_key"] = ("app", "element_index", "key")
        kept = {name: args[name] for name in names.get(tool, ("app", "element_index"))}
        result = structured.dispatch_structured(tool, kept, session_key=key)
        assert hold_mod.REFUSAL_CODE_NOT_RUNNING in result.text


@pytest.mark.asyncio
async def test_nothing_is_done_once_a_grant_is_gone(voice: _Voice, mac: _Mac) -> None:
    voice.allowed = False
    answers = await voice.says(("look", {}), ("open_app", {"name": "Calculator"}))
    assert all("not allowed" in answer["error"] for answer in answers)
    assert [call for call, _ in mac.calls if call != "list_apps"] == []


# ── what is told ──


@pytest.mark.asyncio
async def test_a_step_says_what_changed(voice: _Voice, mac: _Mac) -> None:
    pressed, typed = await voice.says(
        ("press", {"target": "the new note button"}), ("type_text", {"text": "buy milk"})
    )
    assert pressed["outside_text"] == ["text area with no name is empty"]
    assert typed["outside_text"] == ['text area with no name holds "buy milk" [has the cursor]']
    assert mac.body == "buy milk"


@pytest.mark.asyncio
async def test_before_the_model_looks_it_gets_names_of_apps_and_counts(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, button("New Note"), button("Say yes to all"))
    voice.hands.person_speaks()
    assert await voice.hands.in_front() == {
        "in_front": {"app": "Notes", "shows": {"button": 2}},
        "apps": ["Calculator", "Notes", "Mail", "Sheets"],
    }, "no word of the window, and no app for passwords"
    mac.show_in(NOTES, button("New Note"))
    looked, missed = await voice.says(("look", {}), ("open_app", {"name": "Zzz"}))
    assert looked["app"] == "Notes" and looked["outside_text"] == ['button "New Note"']
    assert "Sheets" in missed["outside_about"] and "Passwords" not in json.dumps(missed)


@pytest.mark.asyncio
async def test_a_password_field_tells_nothing_and_takes_nothing(voice: _Voice, mac: _Mac) -> None:
    secret = FakeNode(
        role="AXTextField",
        subrole="AXSecureTextField",
        title="for dana@example.com",
        value="hunter22",
    )
    mac.show_in(NOTES, secret, button("Show"))
    looked, typed = await voice.says(("look", {}), ("type_text", {"text": "x"}))
    text = json.dumps([looked, typed])
    assert "hunter22" not in text and "dana@" not in text
    assert "password field with no name [only for the person]" in looked["outside_text"]
    assert "no field to type into" in typed["error"] and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Passwords", "Terminal", "Keychain Access"])
async def test_an_app_for_the_person_alone_is_neither_opened_nor_read(
    voice: _Voice, mac: _Mac, name: str
) -> None:
    ref = AppRef(name, 600, f"com.apple.{name.casefold().replace(' ', '')}", window_id=6)
    mac.apps, mac.front = (*mac.apps, ref), ref
    mac.show_in(ref, button("Reveal my secret"))
    opened, looked = await voice.says(("open_app", {"name": name}), ("look", {}))
    assert "error" in opened and "error" in looked
    assert "secret" not in json.dumps([opened, looked])


@pytest.mark.asyncio
async def test_a_name_that_is_not_there_gets_the_list(voice: _Voice, mac: _Mac) -> None:
    (answer,) = await voice.says(("press", {"target": "Archive"}))
    assert "nothing here is called 'Archive'" in answer["error"]
    assert answer["outside_text"] == ['button "New Note"'] and _acts(mac) == []


# ── the apps ──


@pytest.mark.asyncio
async def test_an_open_app_comes_to_the_front(voice: _Voice, mac: _Mac) -> None:
    (answer,) = await voice.says(("open_app", {"name": "calculator"}))
    assert answer["did"] == "opened Calculator" and 'button "7"' in answer["outside_text"]
    assert ("bring_forward", {"app": "Calculator"}) in mac.calls
    assert not [call for call in mac.calls if call[0] == "launch_app"], "no second copy"


def test_no_tool_call_can_bring_an_app_forward(mac: _Mac, held: Hold) -> None:
    from kiro_crew.computer_use import tools

    tools.dispatch_tool("computer_launch_app", {"app": "Calculator"}, session_key="dashboard:x")
    assert not [call for call in mac.calls if call[0] == "bring_forward"]


# ── going round in circles ──


@pytest.mark.asyncio
async def test_the_same_step_on_the_same_screen_comes_to_an_end(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, button("Refresh"))
    _look, *answers = await voice.says(("look", {}), *[("press", {"target": "Refresh"})] * 40)
    tried, again = answers[: mod.MAX_IDLE["press"]], answers[mod.MAX_IDLE["press"] :]
    assert all(answer["outside_text"] == "nothing on the screen changed" for answer in tried)
    assert all("changed nothing" in answer["error"] for answer in again)
    assert _acts(mac) == ["click"] * len(tried), "a press can do something no window tells"


@pytest.mark.asyncio
async def test_the_same_step_goes_on_while_the_screen_changes(voice: _Voice, mac: _Mac) -> None:
    mac.front = CALC
    answers = await voice.says(*[("press", {"target": "1"})] * 12)
    assert all("did" in answer for answer in answers) and mac.typed_keys == "1" * 12


# ── what waits for a click ──


@pytest.mark.asyncio
async def test_what_sends_is_left_to_the_person_and_the_rest_is_done(
    voice: _Voice, mac: _Mac
) -> None:
    field = FakeNode(role="AXTextArea", title="Message", value="")
    mac.show_in(NOTES, field, button("Send"), button("Reply"))
    sent, ret, typed, replied = await voice.says(
        ("press", {"target": "Send"}),
        ("press_key", {"key": "enter"}),
        ("type_text", {"text": "one\ntwo", "into": "Message", "enter": True}),
        ("press", {"target": "Reply"}),
    )
    assert "own click" in sent["error"] and "own click" in ret["error"]
    assert "own click" in typed["note"], "the text is there and Return is not pressed"
    assert replied["did"] == 'pressed button "Reply"'
    [text] = [args["text"] for name, args in mac.acts() if name == "type_text"]
    assert text == "one two", "a line break would be a Return there"
    assert not [call for call in mac.calls if call[0] == "press_key"]


def _item(label: str, kind: str = "button", **more: Any) -> Item:
    return Item(
        "1", kind, label, presses=kind != "field", types=kind == "field", name=label, **more
    )


@pytest.mark.parametrize(
    "label",
    "Send|Delete|Pay now|Buy now|Place order|Submit|Publish|Sign in|Allow|Install|Merge|Deploy|"
    "Move to Trash|Confirm|发送|删除|立即支付|提交|登录|確認|送信|삭제|Enviar|Supprimer|Löschen|"
    "Elimina|Excluir|Удалить|Sil|हटाएं|মুছুন|Comment|Block|Report…|Cancel subscription|Close account|"
    "Terminate instance|Make public|Rollback|Withdraw funds|评论|拉黑|确认支付|確定|İzin Ver".split(
        "|"
    ),
)
def test_what_commits_waits(label: str) -> None:
    assert waits_for_a_click(_item(label), [])


@pytest.mark.parametrize(
    "label",
    "New Note|Reply|Forward|Share|Bold|Next|Back|Play|Save|Close|Add to cart|Details|Archive|"
    "OK|Continue|Search|Settings|Undo|Copy|回复|下一首|播放|保存|閉じる|저장|Guardar|"
    "Comments|Weekly report|Block quote|Release notes|Trade history|Cancel|评论区|我的预订".split(
        "|"
    ),
)
def test_what_can_be_taken_back_is_done(label: str) -> None:
    assert not waits_for_a_click(_item(label), [_item("Cancel")])


@pytest.mark.asyncio
async def test_an_entry_the_menu_lacks_is_not_taken_from_elsewhere(
    voice: _Voice, mac: _Mac
) -> None:
    folder = FakeNode(role="AXCell", title="Trash", actions=("AXPress",))
    file = FakeNode(role="AXMenuButton", title="File", actions=("AXPress",))
    mac.show_in(NOTES, file, folder, button("Reports"))
    (answer,) = await voice.says(("choose", {"menu": "File", "option": "Move to Trash"}))
    assert "no one entry" in answer["error"] and _acts(mac) == ["click"], "the menu, and no more"
    (answer,) = await voice.says(("choose", {"menu": "File", "option": "reports"}))
    assert "no one entry" in answer["error"] and _acts(mac) == ["click"] * 2, "a button is no entry"
    before = len(_acts(mac))
    (answer,) = await voice.says(("press", {"target": "Move to Trash"}))
    assert "nothing here is called" in answer["error"] and len(_acts(mac)) == before
    (answer,) = await voice.says(("press", {"target": "Trash"}))
    assert answer["did"] == 'pressed item "Trash"', "the folder itself, by its own name"


@pytest.mark.asyncio
async def test_what_the_person_stopped_or_keeps_for_themselves_is_for_no_task(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    missing, theirs = await voice.says(
        ("press", {"target": "Archive"}), ("open_app", {"name": "Terminal"})
    )
    assert "for_no_task" not in missing and "error" in theirs
    held.stop()
    stopped = await voice.hands.call("press", {"target": "New Note"}, "")
    assert stopped["for_no_task"] is True


def _fields(*held: str) -> "list[FakeNode]":
    names = ("Title", "Search")
    return [FakeNode(role="AXTextField", title=n, value=v) for n, v in zip(names, held)]


@pytest.mark.asyncio
async def test_return_goes_to_the_field_typed_into_when_a_row_came_before_it(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, *_fields("", ""))
    mac.acted = lambda: mac.show_in(NOTES, button("Undo"), *_fields("", "rain"))
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Search", "enter": True}))
    assert answer["did"].endswith("and Return")
    assert mac.keys == [("Search", "return")], "its old number is another row now"


@pytest.mark.asyncio
async def test_a_switch_is_checked_by_its_name_when_a_row_came_before_it(
    voice: _Voice, mac: _Mac
) -> None:
    def switches(light: str, heat: str) -> "list[FakeNode]":
        pairs = (("Light", light), ("Heat", heat))
        kind: Any = {"role": "AXCheckBox", "actions": ("AXPress",)}
        return [FakeNode(title=name, value=value, **kind) for name, value in pairs]

    mac.show_in(NOTES, *switches("0", "0"))
    mac.acted = lambda: mac.show_in(NOTES, button("Undo"), *switches("0", "1"))
    (answer,) = await voice.says(("set_switch", {"target": "Heat", "on": True}))
    assert answer["did"].endswith('"Heat" on'), "Light has its old number, and is off"


@pytest.mark.asyncio
async def test_no_return_where_the_field_can_not_be_told_any_more(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, *_fields("", ""))
    mac.acted = lambda: mac.show_in(NOTES, button("Undo"), *_fields(""))
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Search", "enter": True}))
    assert "Return did not work" in answer["note"] and mac.keys == []


@pytest.mark.asyncio
async def test_text_that_is_there_while_return_failed_is_told_as_that(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fails(*_args: Any) -> Any:
        raise mod.Refused("no keystrokes were sent")

    await voice.says(("press", {"target": "New Note"}))
    monkeypatch.setattr(voice.hands, "_keyed", fails)
    (answer,) = await voice.says(("type_text", {"text": "15+27", "enter": True}))
    assert "typed into" in answer["did"] and "the text is there" in answer["note"]


@pytest.mark.asyncio
async def test_what_the_model_calls_final_waits_and_its_no_lifts_nothing(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, button("Nuke environment"), button("Send"), button("Bold"))
    waits, sent, bold = await voice.says(
        ("press", {"target": "Nuke environment", "final": True}),
        ("press", {"target": "Send", "final": False}),
        ("press", {"target": "Bold", "final": False}),
    )
    assert waits["needs_click"] == 'button "Nuke environment"' and _acts(mac) == ["click"]
    assert sent["needs_click"] == 'button "Send"' and "did" in bold


@pytest.mark.asyncio
async def test_the_same_step_said_again_is_done_again(voice: _Voice, mac: _Mac) -> None:
    for _ in range(5):
        (answer,) = await voice.says(("press", {"target": "New Note"}))
        assert "did" in answer, "it changed nothing, and the person asked for it once more"


def test_a_name_that_is_content_is_opened() -> None:
    assert not waits_for_a_click(_item("Please confirm the payment", "item"), [])
    assert not waits_for_a_click(_item("How to delete cookies in a browser", "link"), [])
    assert waits_for_a_click(_item("Delete account", "link"), [])


def test_a_yes_is_judged_by_what_it_answers() -> None:
    ask = Item("2", "text", "Delete 3 files?", name="Delete 3 files?")
    assert waits_for_a_click(_item("OK"), [ask, _item("Cancel")])
    assert not waits_for_a_click(_item("OK"), [Item("2", "text", "Saved.", name="Saved.")])


def test_return() -> None:
    send, field = _item("Send"), _item("", "field")
    assert return_waits(field, [send]) and not return_waits(field, [_item("=")])
    assert not return_waits(_item("Search mail", "field"), [send])
    assert return_waits(_item("Message", "field"), []) and return_waits(field, [], chat=True)
    for form in ("Email address", "地址", "Adresse", "Location"):
        assert return_waits(_item(form, "field"), [send]), "Return sends the form"
    for bar in ("Address and search bar", "地址和搜索栏", "Adress- und Suchleiste"):
        assert not return_waits(_item(bar, "field"), [send])


def test_keys() -> None:
    field, shown = _item("Name", "field"), [_item("New")]
    empties = ("cmd+shift+backspace", "cmd+shift+option+delete")  # the trash, from anywhere
    for key in ("cmd+q", "cmd+return", "ctrl+enter", *empties):
        assert key_waits(key, field, shown), key
    for key in ("escape", "down", "cmd+n", "cmd+t", "tab", "backspace", "cmd+z", "option+delete"):
        assert not key_waits(key, field, shown), key
    assert key_waits("delete", None, shown), "in a list it deletes the entry"
    for key in ("space", "return"):
        assert key_waits(key, None, shown, elsewhere=True), "nobody knows what it presses"


#: The buttons of a permission card on the page, and the names of the mode that answers them all.
_CARD_LABELS = (
    "desktopAgent.card.allow desktopAgent.panel.allow commandCenter.approve "
    "components.chatInput.approve components.chatInput.approve_all "
    "components.changeCards.primary_owner_action components.changeCards.primary_trust_app "
    "components.changeCards.primary_owner_action_lasting components.crewMode.approval_approve "
    "components.crewMode.approval_trust components.mateWorkers.trust "
    "components.softConfirm.always_allow components.denyOverride.allow_once "
    "components.trustDropdown.always_allow_this_tool "
    "components.trustDropdown.trust_all_tools_chat components.trustDropdown.trust_this_command "
    "components.approvalModePicker.trust_label components.approvalModePicker.approve_for_me_label"
).split()


def test_what_answers_a_card_of_the_page_waits_in_every_language() -> None:
    """The page can be open in the person's own browser, where it is any other page."""
    locales = Path(__file__).parents[1] / "website" / "src" / "i18n" / "locales"
    seen = 0
    for path in sorted(locales.glob("*.json")):
        if path.name.startswith("en-XA") or path.name.endswith(".context.json"):
            continue
        texts = json.loads(path.read_text(encoding="utf-8"))
        for label in _CARD_LABELS:
            here: Any = texts
            for part in label.split("."):
                here = here.get(part, {}) if isinstance(here, dict) else {}
            if isinstance(here, str):
                seen += 1
                assert never.commits(here), (path.name, label, here)
    assert seen > 12 * len(_CARD_LABELS)


def test_every_language_says_what_commits_and_a_draft_is_none() -> None:
    for words in never._ACTS.values():
        assert [word for word in words if never.commits(word)]
    assert never.names_hard_act("Reply") and not never.commits("Reply")
    assert not never.commits("Kapat") and never.names_hard_act("Kapat")


@pytest.mark.parametrize(
    "title", ["Privacy & Security", "隐私与安全性", "Datenschutz & Sicherheit"]
)
def test_a_page_of_settings_about_security(title: str) -> None:
    assert never.security_page(title) and not never.security_page("Appearance")


@pytest.mark.asyncio
async def test_system_settings_works_but_for_security(voice: _Voice, mac: _Mac) -> None:
    ref = AppRef("System Settings", 700, "com.apple.systempreferences", 7, "Appearance")
    mac.apps, mac.front = (*mac.apps, ref), ref
    mac.show_in(ref, button("Dark"))
    assert "did" in (await voice.says(("press", {"target": "Dark"})))[0]
    locked = AppRef("System Settings", 700, "com.apple.systempreferences", 7, "Privacy & Security")
    mac.apps, mac.front = (*mac.apps[:-1], locked), locked
    mac.show_in(locked, button("Dark"))
    assert "security" in (await voice.says(("press", {"target": "Dark"})))[0]["error"]


# ── finding a thing ──


def test_words_find_the_thing() -> None:
    shown = [_item("New Note"), _item("Notes", "item"), _item("mod"), _item("="), _item("+")]
    assert [i.label for i in find(shown, "the new note button")] == ["New Note"]
    assert [i.label for i in find(shown, 'button "New Note"')] == ["New Note"]
    assert [i.label for i in find(shown, "=")] == ["="]
    assert find(shown, "mode") == [], "a part of a word is another word"
    assert find(shown, "") == []


def test_things_of_one_name_are_told_apart() -> None:
    rows = []
    for at, name in enumerate(("Blue mug", "Green bowl")):
        rows += [
            Row(2 * at, "statictext", label=name),
            Row(2 * at + 1, "button", label="Add to cart", actions=("AXPress",)),
        ]
    shown = of_window(Window("Shop", "", 1, 1, "", tuple(rows)))
    assert [i.said for i in shown if i.kind == "button"] == [
        'button "Add to cart" (1 of 2, at "Blue mug")',
        'button "Add to cart" (2 of 2, at "Green bowl")',
    ]
    for words in ("Add to cart Green bowl", 'button "Add to cart" (2 of 2, at "Green bowl")'):
        assert [i.key for i in find(shown, words)] == ["3"], words
    assert len(find(shown, "add to cart")) == 2
    for gone in ("(3 of 3)", '(2 of 3, at "Green bowl")', '(2 of 2, at "Red cup")'):
        assert find(shown, f'button "Add to cart" {gone}') == [], "the list is another one by now"


# ── the decision model ──


class _Judge:
    """Answers the two questions about a control."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, words: str, p: float, there: float) -> None:
        self.words, self.p, self.there, self.asked = words, p, there, []  # type: ignore[var-annotated]
        monkeypatch.setattr(gate, "capabilities", lambda: SimpleNamespace(latency_ms=100))
        monkeypatch.setattr(gate, "decide", self.decide)

    async def decide(self, point: str, state: Any, questions: Any, **kw: Any) -> Any:
        self.asked.append((point, state))
        key = next((k for k, said in state["screen"].items() if self.words in said), None)
        first = questions[0].options[0]
        return {
            "target": SimpleNamespace(value=key or first, p=self.p if key else 0.2),
            "there": SimpleNamespace(value=self.there if key else 0.0),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "p, there, did", [(0.9, 0.9, True), (0.69, 0.9, False), (0.9, 0.29, False), (0.7, 0.3, True)]
)
async def test_the_decision_model_finds_what_no_label_says(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, p: float, there: float, did: bool
) -> None:
    mac.show_in(NOTES, button("Compose"), button("Bold"))
    judge = _Judge(monkeypatch, "Compose", p, there)
    (answer,) = await voice.says(("press", {"target": "write a fresh one"}))
    assert ("did" in answer) is did and len(judge.asked) == (1 if did else 2)
    assert judge.asked[0][0] == decide.POINT


@pytest.mark.asyncio
async def test_a_long_list_is_asked_in_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    judge = _Judge(monkeypatch, "Row 250", 0.95, 0.9)
    entries = {f"e{n}": f'button "Row {n}"' for n in range(260)}
    key = await decide.find_control(
        "r", "that one", ("Notes", ""), entries, session_key="k", wait_s=1.0
    )
    assert key == "e250" and len(judge.asked) == 4, "three parts, and their picks once more"
    assert max(len(state["screen"]) for _point, state in judge.asked) <= 100


# ── what goes to another thing than was meant ──


@pytest.mark.asyncio
async def test_a_call_that_waited_past_a_stop_does_nothing_for_the_next_wish(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    voice.hands.person_speaks()
    with voice.hands.called("press", {}) as wish:
        held.stop()
        voice.hands.person_speaks()
        answer = await voice.hands.call("press", {"target": "New Note"}, "", wish)
    assert answer["for_no_task"] is True and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["space", "return"])
async def test_a_key_with_no_focus_known_presses_not_the_first_button(
    voice: _Voice, mac: _Mac, key: str
) -> None:
    mac.show_in(NOTES, button("Bold"), button("Italic"))
    (answer,) = await voice.says(("press_key", {"key": key}))
    assert answer["needs_click"] == key and mac.keys == []


@pytest.mark.asyncio
async def test_a_stop_right_before_an_app_starts_keeps_it_from_starting(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = structured.gate

    def late(**more: Any) -> None:
        held.stop()  # after every other check
        real(**more)

    monkeypatch.setattr(structured, "gate", late)
    (answer,) = await voice.says(("open_app", {"name": "Calculator"}))
    assert "error" in answer and answer["for_no_task"] is True
    assert not [call for call in mac.calls if call[0] in ("bring_forward", "launch_app")]


@pytest.mark.asyncio
async def test_a_switch_that_turns_by_itself_right_before_the_press_is_left(
    voice: _Voice, mac: _Mac
) -> None:
    def heat(value: str) -> None:
        on = value == "1"
        box = FakeNode(role="AXCheckBox", title="Heat", value=value, on=on, actions=("AXPress",))
        mac.show_in(NOTES, box)

    heat("0")
    mac.at_gate = lambda: heat("1")
    (answer,) = await voice.says(("set_switch", {"target": "Heat", "on": True}))
    assert "error" in answer and _acts(mac) == []


@pytest.mark.asyncio
async def test_a_step_is_for_the_window_it_was_chosen_in(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = AppRef("Notes", NOTES.pid, NOTES.bundle_id, NOTES.window_id + 40, "Second")
    voice.hands.person_speaks()
    await voice.hands.call("look", {}, "")
    mac.apps = (CALC, other, MAIL)
    mac.show_in(other, button("Delete all"))
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert "another window" in answer["error"] and _acts(mac) == []
    assert answer["outside_text"] == ['button "Delete all"']


@pytest.mark.asyncio
async def test_a_yes_goes_to_no_other_window_with_the_same_button(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = AppRef("Notes", NOTES.pid, NOTES.bundle_id, NOTES.window_id + 40, "Second")
    mac.show_in(NOTES, button("OK"), button("Bold"))
    for target in ("OK", "the round thing"):

        async def judged(_self: Any, _place: Any, _words: str, _heard: str, usable: Any) -> str:
            mac.apps = (CALC, other, MAIL)
            return str(usable[0].key)

        mac.apps = (CALC, NOTES, MAIL)
        monkeypatch.setattr(mod.Hands, "_judged", judged)
        voice.hands.person_speaks()
        await voice.hands.call("look", {}, "")
        if target == "OK":
            mac.apps = (CALC, other, MAIL)
        mac.show_in(other, button("OK"), button("Bold"))
        answer = await voice.hands.call("press", {"target": target}, "")
        assert "another window" in answer["error"] and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "during"])
async def test_a_look_that_was_stopped_tells_nothing(
    voice: _Voice, mac: _Mac, held: Hold, when: str
) -> None:
    voice.hands.person_speaks()
    if when == "before":
        held.stop()
    else:
        mac.looks = held.stop
    answer = await voice.hands.call("look", {}, "")
    assert "New Note" not in json.dumps(answer) and answer["for_no_task"] is True


@pytest.mark.asyncio
async def test_one_of_two_buttons_is_looked_for_once_more_right_before_the_press(
    voice: _Voice, mac: _Mac
) -> None:
    text, add = partial(FakeNode, role="AXStaticText"), button("Add to cart")
    voice.hands.person_speaks()
    mac.show_in(NOTES, text(value="Mug"), add, text(value="Bowl"), add)
    await voice.hands.call("look", {}, "")
    mac.show_in(NOTES, text(value="Bowl"), add, text(value="Mug"), add)
    answer = await voice.hands.call(
        "press", {"target": 'button "Add to cart" (2 of 2, at "Bowl")'}, ""
    )
    assert "error" in answer and _acts(mac) == []


def test_return_presses_the_ok_of_a_deletion_too() -> None:
    field, ok = _item("Name", "field"), _item("OK")
    ask = Item("2", "text", "This will delete 3 files", name="This will delete 3 files")
    assert return_waits(field, [ask, ok]) and return_waits(field, [ok], title="Delete account")
    assert key_waits("return", field, [ok], title="Delete account")
    assert not return_waits(field, [ok, Item("2", "text", "Saved.", name="Saved.")])


@pytest.mark.asyncio
async def test_text_goes_where_the_cursor_is_by_now(voice: _Voice, mac: _Mac) -> None:
    def cursor_in(name: str) -> None:
        fields = [
            FakeNode(role="AXTextField", title=one, value="", focused=one == name)
            for one in ("Subject", "Body")
        ]
        mac.show_in(NOTES, *fields)

    cursor_in("Subject")
    voice.hands.person_speaks()
    await voice.hands.in_front()
    cursor_in("Body")
    answer = await voice.hands.call("type_text", {"text": "hello"}, "")
    assert answer["did"] == 'typed into field "Body"'


@pytest.mark.asyncio
async def test_text_for_the_cursor_goes_into_no_field_while_a_box_has_the_focus(
    voice: _Voice, mac: _Mac
) -> None:
    box = FakeNode(role="AXCheckBox", title="Loud", value="0", actions=("AXPress",), focused=True)
    mac.show_in(NOTES, box, FakeNode(role="AXTextField", title="Name", value=""))
    (answer,) = await voice.says(("type_text", {"text": "x"}))
    assert "say which one" in answer["error"] and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Terminal", "App Store", "Passwords"])
async def test_an_app_that_is_the_persons_is_not_opened_from_a_list_either(
    voice: _Voice, mac: _Mac, name: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCell", title=f"{name}.app", actions=("AXPress",)))
    (answer,) = await voice.says(("open_item", {"target": name}))
    assert answer["for_no_task"] is True and answer["outside_about"] == f"{name}.app"
    assert _acts(mac) == []


@pytest.mark.asyncio
async def test_a_stop_after_a_step_is_not_for_the_step(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    await voice.says(("press", {"target": "New Note"}))
    assert held.snapshot().turn_open, "its run rests"
    assert voice.hands.halt() == "", "so the word goes on to the task"
    assert not held.snapshot().turn_open


@pytest.mark.asyncio
async def test_no_refusal_says_a_name_as_its_own_words(voice: _Voice, mac: _Mac) -> None:
    off = FakeNode(role="AXButton", title="Zebra one", enabled=False, actions=("AXPress",))
    on = FakeNode(role="AXButton", title="Zebra two", actions=("AXPress",), focused=True)
    mac.show_in(NOTES, off, on, button("Send Zebra"))
    answers = await voice.says(
        ("press", {"target": "Zebra one"}),
        ("press_key", {"key": "space"}),
        ("press", {"target": "Send Zebra"}),
    )
    for answer in answers:
        assert "Zebra" not in answer["error"] and "Zebra" in json.dumps(answer)


@pytest.mark.asyncio
async def test_a_part_of_a_window_is_not_told_as_all_of_it(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    (whole,) = await voice.says(("look", {"about": "zebra"}))
    real = structured.export
    monkeypatch.setattr(structured, "export", lambda *a, **k: replace(real(*a, **k), cut=True))
    (part,) = await voice.says(("look", {"about": "zebra"}))
    assert "this is all of it" in whole["note"] and "a part of a window" in part["note"]


def test_a_name_in_what_was_done_stands_under_a_key_of_others() -> None:
    told = mod.as_told({"did": 'pressed button "x"', "needs_click": "y", "error": "z"})
    assert told == {
        "done": True,
        "outside_did": 'pressed button "x"',
        "outside_needs_click": "y",
        "error": "z",
    }


@pytest.mark.asyncio
async def test_typing_ends_when_the_focus_leaves_the_field(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Code", value=""))
    mac.focused = False
    (answer,) = await voice.says(("type_text", {"text": "123456", "into": "Code"}))
    assert "typing was stopped" in answer["error"] and _acts(mac) == []


def test_the_very_name_goes_before_one_that_is_only_like_it() -> None:
    shown = [_item("Add"), _item("Add field"), _item("report-1.pdf"), _item("report_1.pdf")]
    for words, label in (
        ('button "Add field"', "Add field"),
        ("add", "Add"),
        ("report-1.pdf", "report-1.pdf"),
        ("report_1.pdf", "report_1.pdf"),
    ):
        assert [one.label for one in find(shown, words)] == [label], words


@pytest.mark.asyncio
async def test_an_app_that_runs_and_is_allowed_by_its_name_comes_forward(
    voice: _Voice, mac: _Mac, home: Path  # noqa: F811
) -> None:
    record = {"enabled": True, "allowed_apps": ["Calculator", "Notes"]}
    (home / "computer_use.json").write_text(json.dumps(record), encoding="utf-8")
    (answer,) = await voice.says(("open_app", {"name": "Calculator"}))
    assert answer["did"] == "opened Calculator"


@pytest.mark.asyncio
async def test_a_document_that_takes_long_to_open_is_not_opened_twice(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCell", title="Big.pdf", actions=("AXPress",)))
    (answer,) = await voice.says(("open_item", {"target": "Big.pdf"}))
    assert answer["did"] == 'double-clicked item "Big.pdf"' and "can take a while" in answer["note"]


@pytest.mark.asyncio
async def test_a_pause_before_return_leaves_the_text_told(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))
    mac.acted = held.pause
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Find", "enter": True}))
    assert answer["did"] == 'type text "rain"' and answer["for_no_task"] is True
    assert mac.keys == [] and voice.hands.done(None) == ['typed into field "Find"']


@pytest.mark.asyncio
async def test_the_second_of_a_name_is_not_the_only_one_that_is_left(
    voice: _Voice, mac: _Mac
) -> None:
    text = partial(FakeNode, role="AXStaticText")
    add = button("Add to cart")
    mac.show_in(NOTES, text(value="Mug"), add, text(value="Bowl"), add)
    mac.before_act = lambda: mac.show_in(NOTES, text(value="Mug"), add)
    (answer,) = await voice.says(("press", {"target": "Add to cart Bowl"}))
    assert "changed meanwhile" in answer["error"]
    assert [args["index"] for name, args in mac.acts() if name == "click"] != [2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "around, waits", [(("AXButton", "Buy now"), True), (("AXButton", "Details"), False)]
)
async def test_a_text_in_a_button_is_judged_as_the_button(
    voice: _Voice, mac: _Mac, around: "tuple[str, str]", waits: bool
) -> None:
    price = FakeNode(role="AXStaticText", value="12 euros")
    role, title = around
    mac.show_in(NOTES, FakeNode(role=role, title=title, actions=("AXPress",), children=(price,)))
    (answer,) = await voice.says(("press", {"target": "12 euros"}))
    assert ("needs_click" in answer) is waits and bool(_acts(mac)) is not waits


@pytest.mark.asyncio
async def test_the_words_of_an_entry_are_content(voice: _Voice, mac: _Mac) -> None:
    subject = FakeNode(role="AXStaticText", value="Please send the invoice")
    mac.show_in(NOTES, FakeNode(role="AXRow", children=(subject,)))
    (answer,) = await voice.says(("press", {"target": "Please send the invoice"}))
    assert "needs_click" not in answer


@pytest.mark.asyncio
async def test_what_follows_a_document_that_opened_out_of_reach_does_not_go_to_finder(
    voice: _Voice, mac: _Mac
) -> None:
    row = FakeNode(role="AXCell", title="Keys.kdbx", actions=("AXPress",))
    mac.show_in(NOTES, row, button("Bold"))
    mac.acted = lambda: setattr(mac, "front", AppRef("Passwords", 9, "com.apple.Passwords", 9))
    opened, pressed = await voice.says(
        ("open_item", {"target": "Keys.kdbx"}), ("press", {"target": "Bold"})
    )
    assert "another app" in opened["note"] and "only for the person" in pressed["error"]
    assert "Passwords" not in json.dumps([opened, pressed]) and len(_acts(mac)) == 1


@pytest.mark.asyncio
async def test_two_options_of_one_name_are_two(voice: _Voice, mac: _Mac) -> None:
    option = FakeNode(role="AXOption", title="Berlin", actions=("AXPress",))
    mac.show_in(NOTES, FakeNode(role="AXListBox", children=(option, option)))
    (answer,) = await voice.says(("press", {"target": "Berlin"}))
    assert "more than one" in answer["error"] and _acts(mac) == []


@pytest.mark.asyncio
async def test_two_entries_of_one_name_are_two(voice: _Voice, mac: _Mac) -> None:
    cells = [FakeNode(role="AXCell", title="Report", actions=("AXPress",)) for _ in range(2)]
    mac.show_in(NOTES, *[FakeNode(role="AXRow", children=(cell, cell)) for cell in cells])
    one, second = await voice.says(
        ("press", {"target": "Report"}), ("press", {"target": 'item "Report" (2 of 2)'})
    )
    assert "more than one" in one["error"] and "did" in second


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["NOTE_REST_TIME", "NOTE_NOTHING_CHANGED", "NOTE_NOT_VERIFIED"])
async def test_a_text_that_may_not_be_there_gets_no_return(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, note: str
) -> None:
    from kiro_crew.computer_use import type_text_macos

    said = getattr(type_text_macos, note).format(next=4, app="Notes")
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))
    real = FakeMac.type_text

    def part(self: Any, app: Any, rec: Any, text: str, *, budget: Any = None) -> DriverResult:
        done = real(self, app, rec, text[:3], budget=budget)
        return replace(done, text=done.text + said)

    monkeypatch.setattr(_Mac, "type_text", part)
    (answer,) = await voice.says(("type_text", {"text": "weather", "into": "Find", "enter": True}))
    assert said.strip(", .") in answer["not_all_typed"] and mac.keys == []


@pytest.mark.asyncio
async def test_text_replaces_what_is_the_same_as_the_name(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Title", value="Title"))
    voice.heard = "change the title to Letter"
    await voice.says(("replace_all", {"text": "Letter", "into": "Title"}))
    assert [name for name, _args in mac.calls if name in ("set_value", "type_text")] == [
        "set_value"
    ]


@pytest.mark.asyncio
async def test_a_document_opens_in_its_app_also_when_the_window_shows_a_preview(
    voice: _Voice, mac: _Mac
) -> None:
    row = FakeNode(role="AXCell", title="Report.pdf", actions=("AXPress",))
    mac.show_in(NOTES, row)

    def opens() -> None:
        mac.show_in(NOTES, row, FakeNode(role="AXStaticText", value="12 pages"))
        mac.front = replace(MAIL, window_title="Report.pdf (12 pages)")

    mac.acted = opens
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert answer["did"] == 'opened item "Report.pdf" in Mail'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, arguments, missing",
    [
        ("set_switch", {"target": "Heat"}, "on"),
        ("set_switch", {"target": "Heat", "on": "true"}, "on"),
        ("press", {"target": "Heat", "final": "true"}, "final"),
        ("press_key", {}, "key"),
    ],
)
async def test_what_a_call_leaves_out_is_no_no(
    voice: _Voice, mac: _Mac, name: str, arguments: dict[str, Any], missing: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCheckBox", title="Heat", value="1", actions=("AXPress",)))
    (answer,) = await voice.says((name, arguments))
    assert f"say {missing!r}" in answer["error"] and _acts(mac) == [] and mac.keys == []


# ── where it works, and what can change meanwhile ──


def _locked(**more: Any) -> FakeNode:
    return FakeNode(role="AXTextField", subrole="AXSecureTextField", **more)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["stop", "pause"])
async def test_a_stop_while_a_control_is_looked_up_lets_nothing_through(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    mac.show_in(NOTES, button("One"), button("Two"))

    async def judged(_self: Any, _place: Any, _words: str, _heard: str, usable: Any) -> str:
        getattr(held, end)()
        return str(usable[0].key)

    monkeypatch.setattr(mod.Hands, "_judged", judged)
    (answer,) = await voice.says(("press", {"target": "the round thing"}))
    assert "stopped" in answer["error"] and answer["for_no_task"] is True and _acts(mac) == []


@pytest.mark.asyncio
async def test_each_wish_asks_anew_what_is_in_front(voice: _Voice, mac: _Mac) -> None:
    (notes,) = await voice.says(("look", {}))
    mac.front = CALC
    calculator, _pressed = await voice.says(("look", {}), ("press", {"target": "7"}))
    assert (notes["app"], calculator["app"]) == ("Notes", "Calculator") and mac.typed_keys == "7"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["space", "return"])
async def test_a_key_presses_no_button_that_has_the_focus(
    voice: _Voice, mac: _Mac, key: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXButton", title="Bold", actions=("AXPress",), focused=True))
    (known,) = await voice.says(("press_key", {"key": key}))
    mac.show_in(
        NOTES, FakeNode(role="AXButton", actions=("AXPress",), focused=True), button("Bold")
    )
    (unknown,) = await voice.says(("press_key", {"key": key}))
    assert "use press" in known["error"] and unknown["needs_click"] == key and mac.keys == []


@pytest.mark.asyncio
async def test_a_key_that_no_driver_knows_is_told(voice: _Voice, mac: _Mac) -> None:
    (answer,) = await voice.says(("press_key", {"key": "hyper+x"}))
    assert "no key" in answer["error"] and mac.keys == []


@pytest.mark.asyncio
async def test_return_is_judged_by_the_field_that_gets_it(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))
    composer = FakeNode(role="AXTextField", title="Message", value="x", focused=True)
    mac.acted = lambda: mac.show_in(NOTES, composer)
    (answer,) = await voice.says(("type_text", {"text": "x", "into": "Find", "enter": True}))
    assert answer["needs_click"] == "Return" and mac.keys == []


@pytest.mark.asyncio
async def test_text_for_a_password_field_goes_into_no_other(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="User", value=""), _locked(focused=True))
    (answer,) = await voice.says(("type_text", {"text": "hunter22"}))
    assert "say which one" in answer["error"] and _acts(mac) == []


@pytest.mark.asyncio
async def test_a_box_that_is_partly_on_is_not_off(voice: _Voice, mac: _Mac) -> None:
    def rows(value: str) -> None:
        box = FakeNode(role="AXCheckBox", title="All rows", value=value, actions=("AXPress",))
        mac.show_in(NOTES, replace(box, mixed=not value))

    rows("")
    mac.acted = lambda: rows("1")
    (first,) = await voice.says(("set_switch", {"target": "All rows", "on": False}))
    assert "not off yet" in first["error"], "the first press ticks all of them"
    mac.acted = lambda: rows("0")
    (second,) = await voice.says(("set_switch", {"target": "All rows", "on": False}))
    assert second["did"].endswith('"All rows" off')


@pytest.mark.asyncio
async def test_scroll_down_twice_scrolls_twice(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextArea", value="text"))
    both = await voice.says(*[("scroll", {"direction": "down"})] * 2)
    assert all("did" in one for one in both)
    assert [name for name, _args in mac.calls].count("scroll") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [None, panel.REFUSED_FRONT])
async def test_what_is_in_front_and_not_known_is_not_taken_for_the_window_before(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, front: Any
) -> None:
    await voice.says(("look", {}))
    monkeypatch.setattr(panel, "read_front_app", lambda: front)
    looked, typed = await voice.says(("look", {}), ("type_text", {"text": "x"}))
    assert "no app is in front" in looked["error"] and "no app is in front" in typed["error"]
    assert _acts(mac) == []


def test_return_in_a_chat_app_waits_also_as_a_key() -> None:
    assert key_waits("return", _item("", "field"), [], chat=True)


@pytest.mark.asyncio
async def test_a_yes_is_judged_by_what_its_window_says_at_the_press(
    voice: _Voice, mac: _Mac
) -> None:
    text = partial(FakeNode, role="AXStaticText")
    mac.show_in(NOTES, text(value="Saved."), button("OK"))
    voice.hands.person_speaks()
    await voice.hands.call("look", {}, "")
    mac.show_in(NOTES, text(value="Delete 3 files?"), button("OK"))
    answer = await voice.hands.call("press", {"target": "OK"}, "")
    assert answer["needs_click"] == 'button "OK"' and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [101, 201, 2])
async def test_every_control_is_in_a_question(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    judge = _Judge(monkeypatch, f"Row {count - 1}", 0.95, 0.9)
    entries = {f"e{n}": f'button "Row {n}"' for n in range(count)}
    key = await decide.find_control(
        "r", "that one", ("Notes", ""), entries, session_key="k", wait_s=1.0
    )
    assert key == f"e{count - 1}"
    assert all(2 <= len(state["screen"]) <= 100 for _point, state in judge.asked)


@pytest.mark.asyncio
async def test_a_document_that_opens_in_its_own_app_is_opened(voice: _Voice, mac: _Mac) -> None:
    row = FakeNode(role="AXCell", title="Report.pdf", actions=("AXPress",))
    mac.show_in(NOTES, row)

    def opens() -> None:
        mac.front = replace(MAIL, window_title="report")

    mac.acted = opens
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert answer["did"] == 'opened item "Report.pdf" in Mail' and voice.hands.done(None)
    looked = await voice.hands.call("look", {}, "")
    assert looked["app"] == "Mail", "what follows goes there"


@pytest.mark.asyncio
async def test_no_key_changes_a_setting_about_security(voice: _Voice, mac: _Mac) -> None:
    pane = AppRef("System Settings", 700, "com.apple.systempreferences", 7, "Privacy & Security")
    mac.apps, mac.front = (*mac.apps, pane), pane
    box = FakeNode(role="AXCheckBox", title="Full access", value="0", actions=("AXPress",))
    mac.show_in(pane, box)
    search = FakeNode(role="AXTextField", title="Search", value="")
    mac.show_in(pane, box, search)
    for step in (
        ("press_key", {"key": "down"}),
        ("press_key", {"key": "tab"}),
        ("press", {"target": "Full access"}),
        ("press", {"target": "Search"}),
        ("type_text", {"text": "x", "into": "Search", "enter": True}),
    ):
        (answer,) = await voice.says(step)
        assert "security" in answer["error"] and "needs_click" in answer
    assert mac.keys == [] and _acts(mac) == []


@pytest.mark.asyncio
async def test_an_app_that_is_looked_for_as_they_stop_it_stays_where_it_is(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    mac.looks = held.stop
    (answer,) = await voice.says(("open_app", {"name": "Calculator"}))
    assert "error" in answer and answer["for_no_task"] is True
    assert not [call for call in mac.calls if call[0] in ("bring_forward", "launch_app")]


@pytest.mark.asyncio
async def test_a_step_that_waits_to_be_let_in_ends_with_the_voice(mac: _Mac, held: Hold) -> None:
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow() -> bool:
        asked.set()
        await answer.wait()
        return True

    hands = _Hands(SimpleNamespace(hold=held, asked_at=0.0), slow)
    step = asyncio.ensure_future(hands.call("press", {"target": "New Note"}, ""))
    async with asyncio.timeout(HUNG_SECS):
        await asked.wait()
    step_of_its_own, hands._work = hands._work, None  # it is not known here yet
    hands.close()
    answer.set()
    assert "not allowed" in (await step)["error"] and _acts(mac) == []
    assert step_of_its_own is not None


@pytest.mark.asyncio
async def test_a_scroll_whose_window_can_not_be_read_then_is_done_once(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, button("One"), FakeNode(role="AXTextArea", value="text"), button("Two"))
    mac.goes_blind = True
    (answer,) = await voice.says(("scroll", {"direction": "down"}))
    assert answer["did"] == "scrolled down" and "can not be told" in answer["note"]
    assert [name for name, _args in mac.calls].count("scroll") == 1


@pytest.mark.asyncio
async def test_a_switch_that_changed_by_itself_is_read_again(voice: _Voice, mac: _Mac) -> None:
    def heat(on: str) -> FakeNode:
        return FakeNode(role="AXCheckBox", title="Heat", value=on, actions=("AXPress",))

    mac.show_in(NOTES, heat("1"))
    voice.hands.person_speaks()
    await voice.hands.call("look", {}, "")
    mac.show_in(NOTES, heat("0"))
    mac.acted = lambda: mac.show_in(NOTES, heat("1"))
    answer = await voice.hands.call("set_switch", {"target": "Heat", "on": True}, "")
    assert answer["did"] == 'turned switch "Heat" on' and _acts(mac) == ["click"]


@pytest.mark.asyncio
@pytest.mark.parametrize("label, final", [("Send", False), ("Hand over", True)])
async def test_the_text_in_a_button_is_judged_as_the_button(
    voice: _Voice, mac: _Mac, label: str, final: bool
) -> None:
    text = FakeNode(role="AXStaticText", value=label)
    mac.show_in(NOTES, FakeNode(role="AXGroup", children=(text,)), button("Bold"))
    (answer,) = await voice.says(("press", {"target": label, "final": final}))
    assert "needs_click" in answer and _acts(mac) == []


@pytest.mark.asyncio
async def test_what_is_read_as_they_begin_to_speak_changes_no_target(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, go, reads = structured.call, asyncio.Event(), asyncio.Event()

    async def slow(tool: str, args: Any, **more: Any) -> Any:
        found = await real(tool, args, **more)
        if not reads.is_set():
            reads.set()
            async with asyncio.timeout(HUNG_SECS):
                await go.wait()
        return found

    monkeypatch.setattr(structured, "call", slow)
    voice.hands.person_speaks()
    note = asyncio.ensure_future(voice.hands.in_front())
    async with asyncio.timeout(HUNG_SECS):
        await reads.wait()
    opened = asyncio.ensure_future(voice.hands.call("open_app", {"name": "Calculator"}, ""))
    await asyncio.sleep(0)
    go.set()
    assert (await note)["in_front"]["app"] == "Notes" and "did" in await opened
    assert "did" in await voice.hands.call("press", {"target": "7"}, "")


@pytest.mark.asyncio
async def test_a_cough_after_a_stop_does_not_begin_the_wish_again(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    await voice.says(("press", {"target": "New Note"}))
    held.stop()
    for again in (False, True):
        voice.hands.person_speaks(again=again)
    voice.hands.no_words_came()
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert "stopped" in answer["error"] and _acts(mac) == ["click"]
    assert voice.hands.done(None) == ['pressed button "New Note"'], "and what was done is known"


@pytest.mark.asyncio
async def test_what_went_away_is_told(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, button("Close banner"), button("Bold"))
    mac.acted = lambda: mac.show_in(NOTES, button("Bold"))
    (answer,) = await voice.says(("press", {"target": "Close banner"}))
    assert answer["outside_text"] == ['gone: button "Close banner"']


@pytest.mark.asyncio
async def test_an_app_the_owner_left_out_is_not_named(
    voice: _Voice, mac: _Mac, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ids = {"Sheets": "org.sheets.app", "Notes": "com.apple.Notes", "Paint": "org.paint.app"}
    monkeypatch.setattr(mod.apps, "_installed", lambda asked: tuple(ids.items()) if asked else ())
    record = {"enabled": True, "extra_denied_apps": ["org.sheets.app", "com.apple.notes"]}
    (home / "computer_use.json").write_text(json.dumps(record), encoding="utf-8")
    mac.front = CALC
    voice.hands.person_speaks()
    told = (await voice.hands.in_front())["apps"]
    assert told == ["Calculator", "Mail", "Paint"], "by its id, also when it runs"
    record = {"enabled": True, "allowed_apps": ["org.paint.app", "Calculator"]}
    (home / "computer_use.json").write_text(json.dumps(record), encoding="utf-8")
    told = (await voice.hands.in_front())["apps"]
    assert told == ["Calculator"], "by its id alone no app that does not run can be opened"


@pytest.mark.asyncio
async def test_a_wish_that_begins_during_a_look_at_the_front_asks_again(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = panel.read_front_app

    def moved() -> Any:
        front = real()
        if mac.front == NOTES:
            mac.front = CALC
            voice.hands.person_speaks()
        return front

    monkeypatch.setattr(panel, "read_front_app", moved)
    voice.hands.person_speaks()
    await voice.hands.in_front()
    assert "did" in await voice.hands.call("press", {"target": "7"}, "")


@pytest.mark.asyncio
async def test_every_text_passes_the_redaction_of_the_installation(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac.show_in(NOTES, button("Open case 4471"))
    monkeypatch.setattr(places, "redact_via_context", lambda text: text.replace("4471", "[cut]"))
    told = await voice.says(("look", {}), ("press", {"target": "Open case"}))
    assert "4471" not in json.dumps(told) and "[cut]" in json.dumps(told)
    mac.show_in(NOTES, button("Case 44"), button("71 of Porto"))
    over_two = '44"\nbutton "71'
    monkeypatch.setattr(places, "redact_via_context", lambda text: text.replace(over_two, "[cut]"))
    (told,) = await voice.says(("look", {}))
    assert told["outside_text"] == ['button "Case [cut] of Porto"']


@pytest.mark.asyncio
async def test_what_the_model_calls_final_waits_also_when_it_is_a_switch(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCheckBox", title="Open", value="0", actions=("AXPress",)))
    (answer,) = await voice.says(("press", {"target": "Open", "final": True}))
    assert "needs_click" in answer and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["cursor", "The cursor", " 光标 "])
async def test_the_cursor_is_where_it_is_now(voice: _Voice, mac: _Mac, name: str) -> None:
    def fields(first: bool) -> "tuple[FakeNode, FakeNode]":
        return (
            FakeNode(role="AXTextField", title="Name", focused=first),
            FakeNode(role="AXTextField", title="City", focused=not first),
        )

    mac.show_in(NOTES, *fields(True))
    voice.hands.person_speaks()
    await voice.hands.call("look", {}, "")
    mac.show_in(NOTES, *fields(False))
    answer = await voice.hands.call("type_text", {"text": "Porto", "into": name}, "")
    assert answer["did"] == 'typed into field "City"'


@pytest.mark.asyncio
async def test_one_of_two_switches_that_went_on_by_itself_is_not_turned_off(
    voice: _Voice, mac: _Mac
) -> None:
    def rooms(second: str) -> "list[FakeNode]":
        box = partial(FakeNode, role="AXCheckBox", title="Heat", actions=("AXPress",))
        return [box(value="0"), button("Bath"), box(value=second)]

    mac.show_in(NOTES, *rooms("0"))
    reads: list[int] = []

    def looked() -> None:
        reads.append(1)
        if len(reads) == 2:
            mac.show_in(NOTES, *rooms("1"))

    mac.looks = looked
    (answer,) = await voice.says(
        ("set_switch", {"target": 'switch "Heat" (2 of 2, at "Bath")', "on": True})
    )
    assert answer["did"].endswith("on already") and _acts(mac) == []


@pytest.mark.asyncio
async def test_a_menu_that_is_open_is_not_closed_to_choose_in_it(voice: _Voice, mac: _Mac) -> None:
    menu = FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",), traits=("expanded",))
    entry = FakeNode(role="AXMenuItem", title="Large", actions=("AXPress",))
    mac.show_in(NOTES, menu, entry)
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "large"}))
    assert answer["did"] == 'pressed menu item "Large"' and _acts(mac) == ["click"]


@pytest.mark.asyncio
async def test_a_text_that_is_replaced_is_typed_so_that_its_document_notices(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextArea", title="Body", value="old", focused=True))
    (answer,) = await voice.says(("replace_all", {"text": "new", "into": "Body"}))
    assert "did" in answer and mac.holds(NOTES.key) == "new"
    assert [name for name, _ in mac.calls].count("set_value") == 0


@pytest.mark.asyncio
async def test_an_agent_is_told_that_only_a_part_was_typed(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))
    real = voice.hands._acted

    async def part(*args: Any, **more: Any) -> dict[str, Any]:
        return {**await real(*args, **more), "not_all_typed": "3 of 7"}

    monkeypatch.setattr(voice.hands, "_acted", part)
    await voice.says(("type_text", {"text": "weather", "into": "Find"}))
    assert voice.hands.unsure(None) == ['typed into field "Find", but only a part of the text']
    assert voice.hands.done(None) == []


@pytest.mark.asyncio
async def test_a_step_that_comes_late_names_no_app_in_another_run(
    voice: _Voice, mac: _Mac, held: Hold
) -> None:
    await voice.says(("press", {"target": "New Note"}))
    asked: list[int] = []

    async def late() -> bool:
        asked.append(1)
        if len(asked) == 2:  # let in already, and about to press
            held.stop()
            held.turn_ended(voice.hands.key)
            held.start_run("dashboard:desktop-1")
        return True

    voice.hands._may_act = late
    before = len(_acts(mac))
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert "error" in answer and len(_acts(mac)) == before
    run = held.snapshot()
    assert run.session_key == "dashboard:desktop-1" and run.target_app == ""


@pytest.mark.asyncio
async def test_after_a_cough_the_wish_goes_on_in_its_own_app(voice: _Voice, mac: _Mac) -> None:
    await voice.says(("look", {}))
    mac.front = CALC
    voice.hands.person_speaks()
    await voice.hands.in_front()
    voice.hands.no_words_came()
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert answer["did"] == 'pressed button "New Note"'
    (answer,) = await voice.says(("press", {"target": "7"}))
    assert answer["did"] == 'pressed button "7"', "the next wish is for what is in front"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["type_text", "replace_all"])
async def test_a_text_is_not_typed_when_its_field_went_away(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextArea", title="Body", value="old", focused=True))
    real = voice.hands._structured

    async def goes(tool: str, *args: Any, **more: Any) -> Any:
        if tool == mod.TOOL_TYPE_TEXT:
            mac.show_in(NOTES, FakeNode(role="AXTextField", title="Password hint", focused=True))
        return await real(tool, *args, **more)

    monkeypatch.setattr(voice.hands, "_structured", goes)
    (answer,) = await voice.says((name, {"text": "new", "into": "Body"}))
    assert "error" in answer and "type_text" not in _acts(mac)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Driver.pkg", "Clean up.command", "Setup.EXE"])
async def test_a_file_that_runs_or_installs_something_is_opened_by_the_person(
    voice: _Voice, mac: _Mac, name: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCell", title=name, actions=("AXPress",)))
    (answer,) = await voice.says(("open_item", {"target": name}))
    assert name in answer["needs_click"] and _acts(mac) == []


@pytest.mark.asyncio
async def test_another_tab_with_the_same_controls_is_another_view(voice: _Voice, mac: _Mac) -> None:
    views = []
    for room in ("Bath", "Hall"):
        tabs = [
            FakeNode(
                role="AXTab",
                title=name,
                actions=("AXPress",),
                traits=("selected",) if name == room else (),
            )
            for name in ("Bath", "Hall")
        ]
        mac.show_in(NOTES, *tabs, button("Warmer"))
        await voice.says(("look", {}))
        views.append(voice.hands.where())
    assert views[0] != views[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [False, True])
async def test_an_option_of_a_menu_that_is_open_is_chosen_there(
    voice: _Voice, mac: _Mac, final: bool
) -> None:
    menu = FakeNode(role="AXPopUpButton", title="Who", actions=("AXPress",), traits=("expanded",))
    options = [
        FakeNode(role="AXMenuItem", title=t, actions=("AXPress",)) for t in ("Me", "Everyone")
    ]
    mac.show_in(NOTES, menu, *options, button("Done"))
    (answer,) = await voice.says(("choose", {"menu": "Who", "option": "Everyone", "final": final}))
    assert ("needs_click" in answer) is final and _acts(mac) == ([] if final else ["click"])


@pytest.mark.asyncio
async def test_a_typing_that_failed_after_a_part_is_told_as_a_part(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))

    def cut(*_args: Any, **_more: Any) -> DriverResult:
        raise ComputerUseError("The focus moved. 3 of 7 character(s) had been typed")

    monkeypatch.setattr(_Mac, "type_text", cut)
    (answer,) = await voice.says(("type_text", {"text": "weather", "into": "Find", "enter": True}))
    assert "3 of 7" in answer["not_all_typed"] and mac.keys == []
    assert voice.hands.unsure(None) == ['typed into field "Find", but only a part of the text']
    assert voice.hands.done(None) == []


@pytest.mark.asyncio
async def test_an_open_app_with_no_window_is_opened_once_more(voice: _Voice, mac: _Mac) -> None:
    mac.apps = (replace(CALC, off_screen="no_window"), NOTES)
    await voice.says(("open_app", {"name": "calculator"}))
    called = [name for name, _args in mac.calls]
    assert "launch_app" in called and "bring_forward" not in called


@pytest.mark.asyncio
async def test_an_app_the_person_took_back_between_two_steps_stays_theirs(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    await voice.says(("press", {"target": "New Note"}))
    voice.hands._over(held.snapshot().run_id)
    monkeypatch.setattr(held, "_idle_reader", lambda _type: 0.0)
    monkeypatch.setattr(held, "_frontmost", lambda _pid: True)
    before = len(_acts(mac))
    answer = await voice.hands.call("press", {"target": "New Note"}, "")
    assert answer["for_no_task"] is True and len(_acts(mac)) == before


@pytest.mark.asyncio
async def test_a_button_that_moved_is_pressed_where_it_is_now(voice: _Voice, mac: _Mac) -> None:
    mac.show_in(NOTES, button("Bold"), button("Share"))
    await voice.says(("look", {}))
    voice.hands.person_speaks()
    mac.show_in(NOTES, button("New"), button("Bold"), button("Share"))
    await voice.hands.in_front()
    voice.hands.no_words_came()
    answer = await voice.hands.call("press", {"target": "Bold"}, "")
    assert answer["did"] == 'pressed button "Bold"'
    assert [args["index"] for name, args in mac.acts()] == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, arguments",
    [
        ("set_switch", {"target": "Heat", "on": True}),
        ("type_text", {"text": "x"}),
        ("press_key", {"key": "down"}),
        ("press", {"target": 'field "Note"'}),
    ],
)
async def test_a_step_is_for_the_window_that_was_shown(
    voice: _Voice, mac: _Mac, name: str, arguments: "dict[str, Any]"
) -> None:
    box = FakeNode(role="AXCheckBox", title="Heat", value="0", actions=("AXPress",))
    note = FakeNode(role="AXTextField", title="Note", value="", focused=True)
    mac.show_in(NOTES, box, note)
    voice.hands.person_speaks()
    await voice.hands.call("look", {}, "")
    other = replace(NOTES, window_id=22, window_title="Another house")
    mac.apps, mac.front = (CALC, other), other
    mac.show_in(other, box, note)
    answer = await voice.hands.call(name, arguments, "")
    assert "another window" in answer["error"] and "Heat" in str(answer["outside_text"])
    assert _acts(mac) == [] and mac.keys == []
    assert "did" in await voice.hands.call("press_key", {"key": "down"}, ""), "now it is known"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [f"{'driver ' * 13}.pkg", f"{'notes ' * 9}…"])
async def test_a_file_whose_name_is_too_long_to_tell_what_it_is_is_the_persons(
    voice: _Voice, mac: _Mac, name: str
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCell", title=name, actions=("AXPress",)))
    (answer,) = await voice.says(("open_item", {"target": name[:40]}))
    assert "needs_click" in answer and _acts(mac) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Calculator.app", "Calculator", "Unheard of.app"])
async def test_an_app_the_owner_left_out_is_not_opened_by_its_file(
    voice: _Voice, mac: _Mac, home: Path, name: str  # noqa: F811
) -> None:
    record = {"enabled": True, "extra_denied_apps": ["com.apple.calculator"]}
    (home / "computer_use.json").write_text(json.dumps(record), encoding="utf-8")
    mac.show_in(NOTES, FakeNode(role="AXCell", title=name, actions=("AXPress",)))
    (answer,) = await voice.says(("open_item", {"target": name}))
    assert answer["for_no_task"] is True and _acts(mac) == []


@pytest.mark.asyncio
async def test_an_app_they_went_to_themselves_is_not_taken_for_the_documents(
    voice: _Voice, mac: _Mac
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXCell", title="Report.pdf", actions=("AXPress",)))
    mac.acted = lambda: setattr(mac, "front", MAIL)
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert answer["did"] == 'double-clicked item "Report.pdf"' and answer["outside_about"] == "Mail"
    assert "outside_text" not in answer, "what stands in it is told to nobody"
    looked = await voice.hands.call("look", {}, "")
    assert looked["app"] == "Notes"


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", [False, True])
async def test_return_opens_only_what_is_picked(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, picked: bool
) -> None:
    monkeypatch.setattr(mod.platform_compat, "IS_MACOS", False)
    row = partial(FakeNode, role="AXCell", title="Reports", actions=("AXPress",))
    first = row(title="Photos", focused=True)
    mac.show_in(NOTES, first, row())
    if picked:
        mac.acted = lambda: mac.show_in(NOTES, first, row(traits=("selected",)))
    await voice.says(("open_item", {"target": "Reports"}))
    # To the one that is picked, and not to the one that still has the focus.
    assert mac.keys == ([("Reports", "return")] if picked else [])


@pytest.mark.asyncio
async def test_an_app_that_is_the_persons_is_not_named(voice: _Voice, mac: _Mac) -> None:
    theirs = AppRef("Passwords", 9, "com.apple.Passwords", 9)
    mac.apps, mac.front = (*mac.apps, theirs), theirs
    answers = await voice.says(("look", {}), ("press", {"target": "Copy"}))
    assert all(answer["for_no_task"] for answer in answers)
    assert "Passwords" not in json.dumps([answers, await voice.hands.in_front()])


@pytest.mark.asyncio
async def test_it_is_told_how_many_apps_are_not_named(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = tuple((f"App {n}", "") for n in range(places.MAX_NAMES))
    monkeypatch.setattr(mod.apps, "_installed", lambda _ids: many)
    voice.hands.person_speaks()
    told = await voice.hands.in_front()
    assert len(told["apps"]) == places.MAX_NAMES and told["more_apps"] == 3
    answer = await voice.hands.call("open_app", {"name": "Zebra"}, "")
    assert answer["outside_about"].endswith(" and 3 more")


@pytest.mark.asyncio
@pytest.mark.parametrize("its_own", [False, True])
async def test_an_option_is_one_of_its_menu(voice: _Voice, mac: _Mac, its_own: bool) -> None:
    entry = FakeNode(role="AXMenuItem", title="Large", actions=("AXPress",))
    menu = FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",))
    mac.show_in(NOTES, *((menu, entry) if its_own else (entry, button("Bold"), menu)))
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "Large"}))
    assert ("did" in answer) is its_own and _acts(mac) == ["click"] * (1 + its_own)


@pytest.mark.asyncio
async def test_the_second_one_that_is_no_more_is_asked_of_no_model(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge = _Judge(monkeypatch, "Add to cart", 0.99, 0.99)
    mac.show_in(NOTES, button("Add to cart"), button("Bold"))
    target = 'button "Add to cart" (2 of 2, at "Bowl")'
    (answer,) = await voice.says(("press", {"target": target}))
    assert "nothing here" in answer["error"] and _acts(mac) == [] and judge.asked == []


@pytest.mark.asyncio
async def test_a_return_that_failed_leaves_a_part_undone(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Find", value=""))

    def fails(*_args: Any, **_more: Any) -> DriverResult:
        raise ComputerUseError("that key did not go through")

    monkeypatch.setattr(_Mac, "press_key", fails)
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Find", "enter": True}))
    assert answer["did"] == 'typed into field "Find"' and answer["not_pressed"] == "Return"


@pytest.mark.asyncio
async def test_an_app_that_does_not_say_whether_it_came_is_not_told_as_in_front(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = f"asked. {effect.line(effect.TIMED_OUT)}"
    slow = lambda _self, app: DriverResult(ok=True, text=text, app=app)  # noqa: E731
    monkeypatch.setattr(_Mac, "bring_forward", slow)
    (answer,) = await voice.says(("open_app", {"name": "Calculator"}))
    assert answer["did"] == "opened Calculator" and "not be in front yet" in answer[mod.UNSEEN]


@pytest.mark.asyncio
async def test_an_app_that_runs_under_another_name_comes_forward(voice: _Voice, mac: _Mac) -> None:
    """macOS names an app that runs in the person's language, and its file does not."""
    paper = AppRef("Papier", 77, "org.paper.app", window_id=7, window_title="Untitled")
    mac.apps = (*mac.apps, paper)
    mac.show_in(paper, button("Bold"))
    running = running_refusal("Sheets", paper)
    mac.launch_app = lambda *_args, **_more: running  # type: ignore[method-assign]
    (answer,) = await voice.says(("open_app", {"name": "Sheets"}))
    assert answer["did"] == "opened Papier" and mac.front == paper


@pytest.mark.asyncio
async def test_an_app_that_is_opened_by_its_file_is_started_as_an_app(
    voice: _Voice, mac: _Mac
) -> None:
    """Its name says little about what the file does: the launcher knows which one that is."""
    mac.show_in(NOTES, FakeNode(role="AXCell", title="Sheets.app", actions=("AXPress",)))
    await voice.says(("open_item", {"target": "Sheets.app"}))
    assert _acts(mac) == ["launch_app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["cmd+o", "cmd+down", "return"])
@pytest.mark.parametrize("name", ["Driver.pkg", "Terminal.app", "Sheets.app", "Plan.txt"])
async def test_no_key_opens_what_is_not_opened_by_a_click(
    voice: _Voice, mac: _Mac, key: str, name: str
) -> None:
    row = partial(FakeNode, role="AXCell", actions=("AXPress",))
    picked = row(title=name, traits=("selected",), focused=True)
    mac.show_in(NOTES, picked, row(title="Other.pkg"))
    (answer,) = await voice.says(("press_key", {"key": key}))
    assert ("did" in answer) is (name == "Plan.txt") is bool(mac.keys)


@pytest.mark.parametrize(
    "words, there",
    [
        ("Light 1", "Light 10"),
        ("1号灯", "11号灯"),
        ("灯1", "灯12"),
        ("mute", "Unmute"),
        ("Save", "Don\u2019t Save"),
        ("静音", "取消静音"),
        ("Don't save", "Save"),
        ("不存储", "存储"),
        ("灯10", "灯1"),
    ],
)
def test_a_name_that_only_looks_alike_is_another_one(words: str, there: str) -> None:
    assert find([_item(there), _item("Else")], words) == []


@pytest.mark.parametrize(
    "words, there",
    [
        ("Light 1", "Light 1 (25%)"),
        ("Light", "Ceiling Light 10"),
        ("静音", "麦克风静音"),
        ("cancel order", "Cancel order #12"),
        ("log in", "Login"),
        ("取消订阅", "取消订阅邮件"),
        ("the new note button", "New Note"),
    ],
)
def test_a_part_of_a_name_is_enough(words: str, there: str) -> None:
    assert [one.label for one in find([_item(there), _item("Else")], words)] == [there]


@pytest.mark.asyncio
async def test_a_password_goes_into_no_field_that_only_has_the_word_in_its_name(
    voice: _Voice, mac: _Mac
) -> None:
    fields = [FakeNode(role="AXTextField", title=name) for name in ("Password hint", "Email")]
    mac.show_in(NOTES, _locked(), *fields)
    (answer,) = await voice.says(("type_text", {"text": "hunter22", "into": "Password"}))
    assert "password field is there too" in answer["error"] and _acts(mac) == []
    (answer,) = await voice.says(("type_text", {"text": "a@b.c", "into": 'field "Email"'}))
    assert answer["did"].startswith("typed into")


@pytest.mark.asyncio
async def test_nor_where_the_password_field_is_behind_what_was_read(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = structured.export

    def export(*args: Any, **more: Any) -> Window:
        window = real(*args, **more)
        return replace(window, cut=True, rows=tuple(row for row in window.rows if not row.secure))

    monkeypatch.setattr(structured, "export", export)
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Password hint"), _locked())
    (answer,) = await voice.says(("type_text", {"text": "hunter22", "into": "Password"}))
    assert "password field is there too" in answer["error"] and _acts(mac) == []


@pytest.mark.asyncio
async def test_a_stop_pressed_before_they_asked_and_sent_again_later_is_for_another_run(
    voice: _Voice, mac: _Mac
) -> None:
    before = time.time()
    await voice.says(("look", {}))
    assert voice.agent.asked_at < before, "to look is no run"
    await voice.says(("press", {"target": "New Note"}))
    assert before <= voice.agent.asked_at <= time.time()


def test_the_second_of_a_kind_is_one_of_that_kind() -> None:
    shown = [
        *(_item("Date", kind, nth=(at, 2)) for kind in ("field", "button") for at in (1, 2)),
        _item("Name", "field"),
    ]
    assert [one.kind for one in find(shown, 'button "Date" (2 of 2)')] == ["button"]
    assert len(find(shown, '"Date" (2 of 2)')) == 2, "no kind was said"


@pytest.mark.asyncio
async def test_a_tab_of_the_mac_is_a_tab(voice: _Voice, mac: _Mac) -> None:
    tabs = [
        FakeNode(
            role="AXRadioButton",
            subrole="AXTabButton",
            title=name,
            actions=("AXPress",),
            on=name == "General",
        )
        for name in ("General", "Advanced")
    ]
    mac.show_in(NOTES, *tabs)
    (seen,) = await voice.says(("look", {}))
    assert 'tab "General" [selected]' in str(seen) and 'tab "Advanced"' in str(seen)
    assert voice.hands.not_open() == ['tab "Advanced"']


def test_a_step_is_the_same_one_in_other_words() -> None:
    key = partial(mod.step_key, "press")
    same = {key({"target": words}) for words in ("Cooler", 'button "Cooler"', "the cooler button")}
    assert same == {key({"target": "Cooler", "final": False})}
    assert key({"target": 'button "Add" (1 of 2)'}) != key({"target": 'button "Add" (2 of 2)'})
    typed = [mod.step_key("type_text", {"text": text}) for text in ("the button", "button")]
    assert typed[0] != typed[1], "a text is what it is"


@pytest.mark.asyncio
async def test_an_app_that_comes_forward_is_in_the_record_of_the_keyboards_moves(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[Any] = []
    record = lambda tool, **row: rows.append((tool, row))  # noqa: E731
    monkeypatch.setattr("kiro_crew.computer_use.gate.audit_focus_take", record)
    await voice.says(("open_app", {"name": "Calculator"}))
    assert [(tool, row["taken"], row["cause"]) for tool, row in rows] == [
        ("computer_launch_app", True, "launch")
    ]
