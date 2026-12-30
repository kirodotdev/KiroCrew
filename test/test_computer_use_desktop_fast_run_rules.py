"""What a fast desktop run may pick from: the app of a request, its text, the closed lists of
what never runs, and the rows of a window with every credential taken out.

Code alone decides these. What a run does with them is ``test_computer_use_desktop_fast_run.py``.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
import test_computer_use_desktop_fast_run as fast_run
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import MAIL, NOTES, button
from test_computer_use_desktop_fast_run import FRONT, IN_CALC, NOTE, OPEN, _run, _window

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import moves, never
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import AppRef
from kiro_crew.testing.fake_computer_use import FakeNode

# The fake Mac, the hold and the scripted model of the runs.
mac, held, judge = fast_run.mac, fast_run.held, fast_run.judge


@pytest.mark.parametrize("text", ["안녕하세요", "Notes에 안녕 모두 라고 써 줘"])
def test_a_part_of_a_korean_term_is_not_the_term(text: str) -> None:
    assert never.names_hard_act(text) is False
    assert never.names_hard_act("저장 안 함") is True


@pytest.mark.parametrize(
    ("request_text", "text"),
    [
        (NOTE, "hello world"),
        ("in Notes, write down: call mom, then dad", "call mom, then dad"),
        ("type good morning in Notes", "good morning"),
        ("add milk to Notes", "milk"),
        ("打开 Notes 写 你好世界", "你好世界"),
        ("在 Notes 里写上：明天 开会", "明天 开会"),
        ('in Notes write "a  b"', "a  b"),
        ("in Notes write “open", ""),
        ('write "a" and "b" in Notes', ""),
        ("schreib hallo in Notes", ""),
        ("open the typewriter in Notes", ""),
    ],
)
def test_the_text_to_type_is_cut_out_of_the_request_in_code(request_text: str, text: str) -> None:
    assert moves.text_in(request_text, "Notes") == text


def test_two_apps_are_two_though_one_name_holds_the_other() -> None:
    apps = (AppName("Safari"), AppName("Safari Technology Preview"))
    pick = moves.pick_app
    assert pick("open Safari and Safari Technology Preview", FRONT, apps) is None
    assert pick("open Safari Technology Preview", FRONT, apps) == apps[1]
    assert pick("open Safari", FRONT, apps) == apps[0]
    # A word before it that is the shorter name is only a word.
    players = (AppName("Music"), AppName("Music Player"))
    assert pick("pause the music in Music Player", FRONT, players) == players[1]
    # It is written as the app is, not with any capital.
    assert pick("pause it in imoviE", FRONT, (AppName("iMovie"),)) is None
    # The places are counted in the request as it is written.
    assert pick("die Straße, in Music", FRONT, players) == players[0]


SPOTIFY = AppName("Spotify", "com.spotify.client", True, pid=9, window_id=90)


MUSIC = AppName("Music", "com.apple.Music")


@pytest.mark.parametrize(
    ("request_", "picked"),
    [
        ("pause the music", None),
        ("Music off", None),
        ("pause the music in Music", MUSIC),
        ("in Music, pause", MUSIC),
        ("在 Music 里暂停", MUSIC),
        ("pause it", SPOTIFY),
        ("pause the music in Spotify", SPOTIFY),
        ("pause Spotify", SPOTIFY),
        # The name is what is to be typed, or a part of it. Outside of that it counts.
        ("in Music type Spotify", MUSIC),
        ('in Music, type "Meeting Music"', MUSIC),
        ("type Spotify", SPOTIFY),
        ("type Music", SPOTIFY),
        ("write about Music", SPOTIFY),
        # There it can be a place, and the cut of the text a wrong one.
        ("write hello in Music please", None),
        ("写 hello 到 Music 里", None),
        ("write hello in Music", MUSIC),
    ],
)
def test_a_word_that_is_also_an_apps_name_takes_nobody_elsewhere(
    request_: str, picked: "AppName | None"
) -> None:
    assert moves.pick_app(request_, SPOTIFY, (MUSIC,)) == picked


def test_an_app_name_without_capitals_counts_only_for_the_app_in_front() -> None:
    music = AppName("音乐", "com.apple.Music", running=True)
    assert moves.pick_app("暂停音乐", SPOTIFY, (music,)) is None
    assert moves.pick_app("暂停音乐", music, (music, SPOTIFY)) == music


def test_two_open_builds_with_one_name_are_told_apart_only_by_the_one_in_front() -> None:
    builds = tuple(AppName("Editor", f"dev.editor.{n}", running=True) for n in ("a", "b"))
    request = "in Editor type hi"
    assert moves.pick_app(request, FRONT, builds) is None
    assert moves.pick_app(request, builds[0], builds) == builds[0]
    assert moves.pick_app(request, builds[1], builds) == builds[1]
    # The windows of one app are one app, and so is its installed copy.
    assert moves.pick_app(request, FRONT, (builds[0], builds[0], AppName("Editor"))) == builds[0]


def test_two_processes_of_one_app_are_told_apart_only_by_the_one_in_front() -> None:
    copies = tuple(AppName("Editor", "dev.editor", True, pid=pid) for pid in (7, 8))
    request = "in Editor type hi"
    assert moves.pick_app(request, FRONT, copies) is None
    front = replace(copies[1], window_id=80)
    assert moves.pick_app(request, front, copies) == front
    assert not structured.Only("dev.editor", 7).fits(AppRef("Editor", 8, "dev.editor"))


def test_an_app_named_inside_the_text_to_type_is_not_the_app() -> None:
    calc, written = OPEN[:2]
    for request in (
        'in Notes, write "open Calculator"',
        "in Notes, write “Calculator is down”",
        "在 Notes 写「Calculator」",
    ):
        assert moves.pick_app(request, FRONT, OPEN) == written
    assert moves.pick_app('write "see Notes"', FRONT, OPEN) == FRONT
    assert moves.pick_app('"hello" in Calculator', FRONT, OPEN) == calc


@pytest.mark.parametrize(
    ("name", "bundle_id"),
    [
        ("Terminal", ""),
        ("终端", "com.apple.Terminal"),
        ("iTerm2", "com.googlecode.iterm2"),
        ("Warp", "dev.warp.Warp-Stable"),
        ("kitty", "net.kovidgoyal.kitty"),
        ("WezTerm", "com.github.wez.wezterm"),
        ("Alacritty", "org.alacritty"),
        ("Hyper", "co.zeit.hyper"),
    ],
)
def test_every_terminal_a_launch_refuses_is_refused_when_it_runs(name: str, bundle_id: str) -> None:
    assert never.app_refused(name=name, bundle_id=bundle_id) is True


def test_terminals_have_one_list() -> None:
    from kiro_crew.computer_use import launch_macos

    assert launch_macos._REFUSED_BUNDLES.isdisjoint(never.APP_NAMES)
    assert not any(launch_macos.is_terminal("", app) for app in never.APPS)


@pytest.mark.parametrize(
    "label",
    [
        "Don’t Save",
        "Move to Trash",
        "LOG  OUT",
        "Erase…",
        "Send Later",
        "Buy for $0.99",
        "Clear History",
        "Approve and Merge",
        "Не сохранять",
        "로그인",
        "हटाएँ",
        " Yes. ",
        "Push",
        "Push origin",
        "Push to main",
        "推送",
        "Create release",
    ],
)
def test_a_control_with_such_a_name_is_refused(label: str) -> None:
    assert never.control_refused(label) is True


@pytest.mark.parametrize(
    "label",
    [
        *("7", "Add", "Equals", "All Clear", "New Note", "Bold", "Sender"),
        # A Git client has many that publish nothing, and a control can have no name.
        *("Commit", "Fetch origin", "Pull", "Stage all", "Push notifications", "Compare branches"),
        *("Save", "Save All", "Open", "Cancel", "Close", "Undo", "Play", "Sichern", "存储", "保存"),
        *("取消", ""),
    ],
)
def test_an_ordinary_control_is_not(label: str) -> None:
    assert never.control_refused(label) is False


@pytest.mark.parametrize("text", [IN_CALC, NOTE, "在备忘录里写 你好", "write: call mom, I like it"])
def test_words_that_mean_nothing_in_a_request_do_not_keep_it_from_a_run(text: str) -> None:
    assert never.names_hard_act(text) is False


def test_a_secure_element_keeps_only_its_role() -> None:
    secret = FakeNode(
        role="AXTextField",
        subrole="AXSecureTextField",
        title="owner@example.com",
        value="hunter2hunter2",
        actions=("AXPress",),
    )
    window = _window(FakeNode(role="AXWindow", children=(secret,)))
    row = window.rows[1]
    assert (row.secure, row.enabled, row.name, row.actions, row.subrole) == (
        True,
        False,
        "",
        (),
        "",
    )
    assert window.secure is True
    assert "owner@" not in repr(window) and "hunter2" not in repr(window)


def test_a_key_is_taken_out_before_quotes_could_hide_it() -> None:
    from kiro_crew.testing.fake_computer_use import FAKE_CREDENTIAL_FIXTURE, FAKE_LEAKY_TITLE

    word = "pw-" + "7Qx9Zt2Lm4"
    window = _window(
        FakeNode(
            role="AXWindow",
            children=(
                FakeNode(role="AXStaticText", title=FAKE_LEAKY_TITLE),
                FakeNode(role="AXTextArea", value=f"docker login -u me -p {word} example.com"),
            ),
        )
    )
    said = " ".join(row.words for row in window.rows)
    assert FAKE_CREDENTIAL_FIXTURE not in said and word not in said
    assert "docker login" in said


def test_keys_go_also_while_the_owner_reads_them_unhidden(monkeypatch) -> None:
    """The owner can switch hiding off for what they read. The model is not the owner."""
    monkeypatch.setattr("kiro_crew.computer_use.policy.redact_result", lambda text: text)
    word = "pw-" + "7Qx9Zt2Lm4"
    login = FakeNode(role="AXTextArea", value=f"docker login -u me -p {word} example.com")
    window = _window(FakeNode(role="AXWindow", children=(login,)))
    assert word not in window.rows[1].words and "docker login" in window.rows[1].words


def test_a_key_split_over_two_elements_leaves_neither_part(monkeypatch) -> None:
    kind = "RSA " + "PRIVATE KEY-----"
    parts = (f"-----BEGIN {kind}", "MIIEabcd" * 12 + f"\n-----END {kind}")
    window = _window(
        FakeNode(
            role="AXWindow",
            children=tuple(FakeNode(role="AXStaticText", value=part) for part in parts),
        )
    )
    assert "MIIEabcd" not in " ".join(row.words for row in window.rows)


def test_a_long_document_is_an_excerpt_and_its_window_stays_usable() -> None:
    window = _window(
        FakeNode(
            role="AXWindow",
            children=(FakeNode(role="AXTextArea", value="word " * 50_000), button("Bold")),
        )
    )
    assert len(window.rows[1].words) < structured.FIELD_CHARS + 40
    assert window.rows[1].name == ""
    assert (window.rows[2].name, window.cut) == ("Bold", False)


def test_the_operators_text_limit_bounds_what_a_row_holds() -> None:
    from kiro_crew.computer_use.types import Snapshot
    from kiro_crew.testing.fake_computer_use import _walk

    root = FakeNode(
        role="AXWindow",
        title="Notes",
        children=(FakeNode(role="AXStaticText", value="yes " * 5000),),
    )
    elements, _cut, _deep = _walk(root, 500, 50)
    window = structured.export(Snapshot(app=MAIL, elements=elements), text_limit=20)
    assert "yes yes yes" in window.rows[1].words and "yes " * 6 not in repr(window)


def test_a_key_that_starts_in_the_excerpt_and_ends_past_it_is_not_begun() -> None:
    begin = "-----BEGIN RSA " + "PRIVATE KEY-----"
    window = _window(
        FakeNode(
            role="AXWindow",
            children=(FakeNode(role="AXTextArea", value=f"my key\n{begin}\n" + "Ab1" * 5000),),
        )
    )
    assert "Ab1Ab1" not in window.rows[1].words


#: Marks a value that is the description of its element.
DESCRIBED = "description: "
BEDS = "The first bed holds tomatoes, the second bed beans"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "title", "value", "said"),
    [
        ("AXButton", "Send", "", 'press "Send" in Notes.'),
        ("AXButton", 'Say "hi"', "", 'press "Say "hi"" in Notes.'),
        # An icon has its description and nothing else.
        ("AXButton", "", DESCRIBED + "Share", 'press "Share" in Notes.'),
        # A title may hold what the window's text puts between a title and a value.
        ("AXButton", 'Delete "a" = "b"', "", 'press "Delete "a" = "b"" in Notes.'),
        ("AXButton", f"Remove {BEDS}", "", f'press "Remove {BEDS}" in Notes.'),
        ("AXTextField", "To", "", 'type into "To" in Notes.'),
        ("AXTextArea", "Message", BEDS, 'type into "Message" in Notes.'),
        (
            "AXTextArea",
            "",
            BEDS,
            'type into the text field in Notes that already holds "The first bed holds tomatoes, the…".',
        ),
        # Never half a character: the last one here is two code points.
        (
            "AXTextArea",
            "",
            "あ" * 39 + "か\u3099" + "あ" * 9,
            f'type into the text field in Notes that already holds "{"あ" * 39}…".',
        ),
        ("AXTextArea", "", "", "type into a text field in Notes."),
        # One long run of characters is left out of the window's text.
        ("AXTextArea", "", "https://example.com/" + "a" * 300, "type into a text field in Notes."),
        # macOS gives an empty field's description as its value: nobody wrote that in it.
        ("AXTextArea", "", DESCRIBED + "message body", "type into a text field in Notes."),
    ],
)
async def test_a_step_left_to_the_person_is_named(
    monkeypatch, mac, held, judge, role, title, value, said
) -> None:
    """A run over the window as the dispatcher reads it, and the line the chat ends with."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import desktop_replies
    from kiro_crew.dashboard.state import _ChatSlot

    typed = role != "AXButton"
    control = FakeNode(
        role,
        title=title,
        value=value.removeprefix(DESCRIBED),
        actions=("AXPress",),
        described=value.startswith(DESCRIBED),
    )
    if typed:
        control = replace(control, traits=("editable",))
    mac.trees[NOTES.key] = FakeNode(role="AXWindow", title="Notes", children=(control,))
    judge.say[("step", "op")] = "type" if typed else "press"
    judge.say[("step", "type_target" if typed else "press_target")] = "e1"
    judge.say[("risk", "hard_to_undo")] = 0.9
    outcome = await _run(NOTE)
    cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language="en"))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    turn: Any = SimpleNamespace(slot=_ChatSlot("desk-1"), message=NOTE)
    assert await desktop_replies.words(turn, outcome) == (
        f"I didn't {said} It may be hard to undo. Do it yourself, then ask me for the rest."
    )
