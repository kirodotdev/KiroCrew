"""An action's refreshed tree can be the rows that changed, behind ``refresh_diff``.

What these tests pin:

* with the key on and a backend that declares ``diffs_refresh``, every whole refreshed
  tree starts with ``refresh_diff.REPLACED``; with the key off, and on a backend that
  does not declare it, a refreshed tree is the whole tree with no such line, as is a
  ``computer_get_state`` tree;
* with ``computer_use.refresh_diff`` on and a backend that declares
  ``diffs_refresh``, a refresh lists only the changed (``~``) and added (``+``) rows,
  the gone rows' range, each changed trailer line and the focus line, and the cache
  still holds the whole new walk;
* any rule that does not hold sends the whole tree: a row that moved or changed role,
  a renamed window, a cut walk, nothing changed, a trailer line that went away, a
  reply over the length share, a sixth changed-rows reply in a row, redaction that
  joined lines, and a session that was compacted;
* the key is parsed in ``load()``, a literal ``true`` only, and only the macOS and
  Windows drivers declare ``diffs_refresh``.

``refresh_diff`` is imported by the ``rd`` fixture, so on a tree without it each test
that needs it fails on its own instead of the module failing to import.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable, _get_state

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.render import RenderedTree
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    DriverResult,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend, FakeNode
from kiro_crew.testing.synthetic_credentials import B64, synth

_SESSION = "dashboard:main"
_HEADER = "\n\nRefreshed state:\n"


@pytest.fixture(name="rd")
def rd_fixture() -> ModuleType:
    return importlib.import_module("kiro_crew.computer_use.refresh_diff")


def _button(title: str, x: float = 10.0) -> FakeNode:
    return FakeNode(role="AXButton", title=title, actions=("AXPress",), frame=(x, 4, 40, 20))


def _doc(
    value: str = "",
    *,
    title: str = "Notes",
    buttons: "tuple[str, ...] | None" = None,
    focused: bool = True,
) -> FakeNode:
    """A window: a text area first, then one button per title, each with a frame."""
    body = FakeNode(
        role="AXTextArea", title="Body", value=value, frame=(0, 30, 600, 370), focused=focused
    )
    names = _TOOLS if buttons is None else buttons
    rest = tuple(_button(name, 10.0 + 50 * i) for i, name in enumerate(names))
    return FakeNode(role="AXWindow", title=title, frame=(0, 0, 600, 400), children=(body, *rest))


#: The default window's buttons, in order: indices 2 to 12.
_TOOLS = ("Bold", "Save", "Close", *(f"Tool {n}" for n in range(1, 9)))

#: Key armour built from pieces, so no source line carries a key header; the text is
#: byte-identical to a real one, which is what the redactor matches.
_DASHES = "-" * 5
_PRIVATE_KEY = "PRIVATE" + " KEY"


def _pem(edge: str, kind: str) -> str:
    """A *kind* key's (``RSA``, ``OPENSSH``) armour line at *edge* (``BEGIN`` or ``END``)."""
    return f"{_DASHES}{edge} {kind} {_PRIVATE_KEY}{_DASHES}"


def _config(home: Path, **section: object) -> None:
    (home / "config.json").write_text(json.dumps({"computer_use": section}), encoding="utf-8")


@pytest.fixture(name="notes")
def notes_fixture(
    home: Path, keystone: Path, fake_backend: FakeComputerUseBackend
) -> FakeComputerUseBackend:
    """The fake as a backend that may send changed rows, with the key on and a read."""
    _enable(keystone)
    _config(home, refresh_diff=True)
    fake_backend.diffs_refresh = True
    fake_backend.stage_tree(FAKE_FILES_APP.key, _doc())
    _get_state()
    return fake_backend


def _snap() -> Snapshot:
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None
    return snap


def _index_of(title: str) -> int:
    return next(rec.index for rec in _snap().elements if rec.title == title)


def _type(value: str) -> str:
    return _dispatch(TOOL_SET_VALUE, app=FAKE_FILES_APP.name, element_index=1, value=value)


def _restage_on_key(fake: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch, tree: FakeNode):
    """Make the next key press change the window to *tree*, as an app would."""
    press = fake.press_key

    def press_key(app, rec, key, **kwargs):
        fake.stage_tree(FAKE_FILES_APP.key, tree)
        return press(app, rec, key, **kwargs)

    monkeypatch.setattr(fake, "press_key", press_key)


def _press() -> str:
    return _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=1, key="return")


def _refreshed(out: str) -> str:
    assert not out.startswith(ERROR_PREFIX), out
    return out.split(_HEADER, 1)[1]


def _tree() -> str:
    """The window's tree as ``computer_get_state`` reads it, without the screenshot."""
    return _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=False)


def _whole(rd: ModuleType, body: str) -> None:
    """*body* is the whole tree with no line ahead of it, as ``computer_get_state`` sends."""
    assert rd.REPLACED not in body and not body.startswith(rd.ONLY_CHANGED.split(" (")[0])
    assert body == _tree()


class TestAWholeTreeSaysItReplacesTheLastOne:
    def test_an_action_refresh_with_the_key_on_starts_with_the_line(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        out = _dispatch(TOOL_SCROLL, app=FAKE_FILES_APP.name, element_index=1, direction="down")
        body = _refreshed(out)
        assert body.startswith(f"{rd.REPLACED}\nApp=")
        assert body.removeprefix(f"{rd.REPLACED}\n") == _tree()

    def test_an_action_refresh_with_the_key_off_has_no_such_line(
        self, rd: ModuleType, home: Path, notes: FakeComputerUseBackend
    ):
        _config(home, refresh_diff=False)
        body = _refreshed(_type("hello"))
        assert '= "hello"' in body and "Save" in body
        _whole(rd, body)

    def test_a_backend_that_does_not_declare_it_sends_the_whole_tree_with_no_such_line(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        """The Linux drivers and the downloaded driver, whatever the key says."""
        notes.diffs_refresh = False
        _whole(rd, _refreshed(_type("hello")))
        assert (
            cu_index.get_shared_index().shown(FAKE_FILES_APP.window_key, session_key=_SESSION)
            is None
        )

    def test_a_launch_with_the_key_off_has_no_such_line(
        self,
        rd: ModuleType,
        home: Path,
        notes: FakeComputerUseBackend,
        monkeypatch: pytest.MonkeyPatch,
    ):
        _config(home, refresh_diff=False)
        launched = DriverResult(ok=True, app=FAKE_FILES_APP, text="launched Fake Files")
        monkeypatch.setattr(notes, "launch_app", lambda query, **_kw: launched)
        body = _refreshed(_dispatch(TOOL_LAUNCH_APP, app="Fake Files"))
        # A launch's tree comes with a screenshot of the new window.
        tree, shot = body.split("\n\nScreenshot: ", 1)
        _whole(rd, tree)
        assert rd.REPLACED not in shot

    def test_a_launch_answers_with_the_whole_tree(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        # A launch that lands on a window this session was shown, after one row of it
        # changed, in a window large enough that the changed row would fit the share.
        many = (*_TOOLS, *(f"More {n}" for n in range(1, 21)))
        notes.stage_tree(FAKE_FILES_APP.key, _doc(buttons=many))
        _get_state()
        notes.stage_tree(FAKE_FILES_APP.key, _doc("typed", buttons=many))
        launched = DriverResult(ok=True, app=FAKE_FILES_APP, text="launched Fake Files")
        monkeypatch.setattr(notes, "launch_app", lambda query, **_kw: launched)
        body = _refreshed(_dispatch(TOOL_LAUNCH_APP, app="Fake Files"))
        assert body.startswith(f"{rd.REPLACED}\nApp=") and '= "typed"' in body
        # The same change after an action is sent as its row.
        only = rd.ONLY_CHANGED.format(tool="computer_get_state")
        assert _refreshed(_type("typed again")).startswith(only)

    def test_a_read_has_no_such_line(self, rd: ModuleType, notes: FakeComputerUseBackend):
        assert rd.REPLACED not in _get_state()
        assert _get_state().startswith("App=")


class TestOnlyTheChangedRowsAreSent:
    def test_a_changed_row_is_sent_with_the_focus_line(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        body = _refreshed(_type("hello"))
        lines = body.split("\n")
        assert lines[0] == rd.ONLY_CHANGED.format(tool="computer_get_state")
        assert lines[1].startswith("~ ") and '"Body" = "hello"' in lines[1]
        assert lines[2] == 'Focus: element 1 (AXTextArea "Body").'
        assert len(lines) == 3
        # The unchanged rows and trailer lines are not repeated.
        assert "Save" not in body and "Window origin" not in body and "Selected" not in body

    def test_the_cache_still_holds_every_row_of_the_new_walk(self, notes: FakeComputerUseBackend):
        _refreshed(_type("hello"))
        titles = [rec.title for rec in _snap().elements]
        assert titles == ["Notes", "Body", *_TOOLS]
        assert _snap().elements[1].value == "hello"

    def test_the_changed_line_is_the_whole_trees_own_line(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        body = _refreshed(_type("hello"))
        whole = _get_state()
        assert body.split("\n")[1][2:] in whole.split("\n")

    def test_rows_added_after_the_last_are_marked(
        self, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        _restage_on_key(notes, monkeypatch, _doc(buttons=(*_TOOLS, "Done")))
        body = _refreshed(_press())
        added = [line for line in body.split("\n") if line.startswith("+ ")]
        assert len(added) == 1 and '13 button "Done"' in added[0]
        assert not any(line.startswith("~ ") for line in body.split("\n"))

    def test_rows_gone_from_the_end_are_named_and_refused(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        _restage_on_key(notes, monkeypatch, _doc(buttons=_TOOLS[:-2]))
        body = _refreshed(_press())
        assert rd.GONE_ROWS.format(first=11, last=12) in body.split("\n")
        refused = _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=12, key="a")
        assert refused.startswith(ERROR_PREFIX)

    def test_one_gone_row_is_named_alone(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        _restage_on_key(notes, monkeypatch, _doc(buttons=_TOOLS[:-1]))
        assert rd.GONE_ROW.format(index=12) in _refreshed(_press()).split("\n")

    def test_a_changed_trailer_line_is_sent(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        # The window moved and one row changed: the origin line goes with the row.
        _restage_on_key(notes, monkeypatch, _doc("x"))
        monkeypatch.setattr(
            "kiro_crew.testing.fake_computer_use.FAKE_WINDOW_BOUNDS", (300.0, 200.0, 900.0, 600.0)
        )
        lines = _refreshed(_press()).split("\n")
        assert lines[0] == rd.ONLY_CHANGED.format(tool="computer_get_state")
        assert lines[2].startswith("Window origin on screen: x=300,y=200 (900x600).")
        # The selection line did not change, so it is not sent.
        assert not any(line.startswith("Selected text") for line in lines)

    def test_the_counted_replies_go_back_to_the_whole_tree_after_five(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        bodies = [_refreshed(_type(f"v{n}")) for n in range(rd.MAX_IN_A_ROW + 2)]
        heads = [body.split("\n", 1)[0] for body in bodies]
        only = rd.ONLY_CHANGED.format(tool="computer_get_state")
        assert heads[: rd.MAX_IN_A_ROW] == [only] * rd.MAX_IN_A_ROW
        assert heads[rd.MAX_IN_A_ROW] == rd.REPLACED
        # The whole tree starts a new count.
        assert heads[rd.MAX_IN_A_ROW + 1] == only


class TestTheWholeTreeGoesWhenARuleFails:
    @pytest.mark.parametrize(
        "tree",
        [
            # A row inserted before others moves every index after it.
            _doc(buttons=("Italic", *_TOOLS)),
            # The same index now holds another role.
            replace(
                _doc(),
                children=(
                    _doc().children[0],
                    FakeNode(role="AXCheckBox", title="Bold"),
                    *_doc().children[2:],
                ),
            ),
            # A renamed window changes the head lines.
            _doc("x", title="Notes (edited)"),
            # Nothing changed.
            _doc(),
            # The focus line went away.
            _doc("x", focused=False),
        ],
        ids=["moved", "role", "window title", "unchanged", "focus gone"],
    )
    def test_the_reply_is_the_whole_tree(
        self,
        rd: ModuleType,
        notes: FakeComputerUseBackend,
        monkeypatch: pytest.MonkeyPatch,
        tree: FakeNode,
    ):
        _restage_on_key(notes, monkeypatch, tree)
        body = _refreshed(_press())
        assert body.startswith(f"{rd.REPLACED}\nApp=")
        assert "~ " not in body and "nothing changed" not in body.lower()

    def test_a_cut_walk_is_never_compared(self, rd: ModuleType, notes: FakeComputerUseBackend):
        _dispatch("computer_get_state", app=FAKE_FILES_APP.name, max_tree_nodes=3)
        assert _refreshed(_type("hello")).startswith(rd.REPLACED)

    def test_a_reply_over_the_length_share_is_the_whole_tree(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(rd, "MAX_SHARE", 0.05)
        assert _refreshed(_type("hello")).startswith(rd.REPLACED)

    def test_lines_redaction_joined_are_never_compared(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        # An unterminated key header: the redactor masks to the end of the text.
        head, key = _pem("BEGIN", "OPENSSH"), synth(15, B64)
        body = _refreshed(_type(f"{head} {key}"))
        assert body.startswith(rd.REPLACED)
        after = _refreshed(_type(f"{head} {key}x"))
        assert after.startswith(rd.REPLACED)
        assert key not in after

    def test_a_compacted_session_gets_the_whole_tree(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        cu_index.forget_shown(_SESSION)
        assert _refreshed(_type("hello")).startswith(rd.REPLACED)
        # Its snapshots stay: the action itself was not refused.
        assert _snap().elements[1].value == "hello"

    def test_another_sessions_compaction_leaves_this_one(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        cu_index.forget_shown("dashboard:other")
        assert _refreshed(_type("hello")).startswith(rd.ONLY_CHANGED.split(" (")[0])

    def test_a_scroll_with_no_change_is_the_whole_tree(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        out = _dispatch(TOOL_SCROLL, app=FAKE_FILES_APP.name, element_index=1, direction="down")
        assert _refreshed(out).startswith(rd.REPLACED)


class TestTheRulesOnTheirOwn:
    """``_changed_rows`` on two hand-built ``Shown``: 40 rows, row 1's text changed."""

    _ROWS = tuple(f'  {i} button "Tool {i}"' for i in range(40))

    def _shown(self, rd: ModuleType, *, changed: bool = False, **changes: object):
        texts = (self._ROWS[0], self._ROWS[1] + " (pressed)" if changed else self._ROWS[1])
        texts += self._ROWS[2:]
        lines = render.TreeLines(
            body="\n".join(("App=x", "", *texts)),
            head=("App=x", ""),
            rows=texts,
            trailer=("", "", "", ""),
        )
        base = rd.Shown(
            window="w",
            budget=(10, 10, 10),
            rows=tuple((i, "button", "", 1) for i in range(len(texts))),
            lines=lines,
        )
        return replace(base, **changes)

    def test_the_same_window_and_budget_is_compared(self, rd: ModuleType):
        before, after = self._shown(rd), self._shown(rd, changed=True)
        text = rd._changed_rows(before, after, after.lines.body)
        assert text is not None and text.split("\n")[1] == f"~ {after.lines.rows[1]}"

    @pytest.mark.parametrize(
        "changes",
        [
            {"budget": (10, 10, 20)},
            {"window": "other"},
            {
                "rows": (
                    (0, "button", "", 1),
                    (1, "button", "", 2),
                    *((i, "button", "", 1) for i in range(2, 40)),
                )
            },
        ],
        ids=["budget", "window", "depth"],
    )
    def test_another_walk_is_never_compared(self, rd: ModuleType, changes: dict):
        before, after = self._shown(rd), self._shown(rd, changed=True, **changes)
        assert rd._changed_rows(before, after, after.lines.body) is None

    def test_a_reply_that_is_not_the_whole_trees_text_is_never_built(self, rd: ModuleType):
        before, after = self._shown(rd), self._shown(rd, changed=True)
        assert rd._changed_rows(before, after, "x" + after.lines.body) is None


class TestTheTreeLines:
    def _snap(self, root: FakeNode, **changes: object) -> Snapshot:
        fake = FakeComputerUseBackend()
        fake.stage_tree(FAKE_FILES_APP.key, root)
        from kiro_crew.computer_use.types import SnapshotRequest

        snap = fake.snapshot(FAKE_FILES_APP, SnapshotRequest(want_image=False)).snapshot
        assert snap is not None
        return replace(snap, **changes)

    def test_a_whole_tree_has_one_line_per_row_and_four_trailer_slots(self):
        snap = self._snap(_doc("hi"))
        tree = render.render_tree(snap, text_limit=200)
        assert tree.lines is not None
        assert tree.lines.head == (
            "App=dev.kirocrew.fake.files (pid 4101)",
            'Window: "Notes", App: Fake Files.',
            "",
        )
        assert len(tree.lines.rows) == len(snap.elements)
        window, origin, focus, selection = tree.lines.trailer
        assert window == f"Window id: {snap.app.window_id}."
        assert origin.startswith("Window origin") and focus.startswith("Focus:")
        assert selection.startswith("Selected text:")
        assert tree.lines.body == str(tree)

    def test_an_absent_trailer_line_is_an_empty_slot(self):
        snap = self._snap(replace(_doc(focused=False), frame=None))
        snap = replace(snap, app=replace(snap.app, window_id=0))
        tree = render.render_tree(snap, text_limit=200)
        assert tree.lines is not None and tree.lines.trailer == ("", "", "", "")

    @pytest.mark.parametrize(
        "changes", [{"truncated": True}, {"depth_truncated": True}, {"elements": ()}]
    )
    def test_a_cut_or_empty_walk_has_none(self, changes: dict):
        tree = render.render_tree(self._snap(_doc(), **changes), text_limit=200)
        assert tree.lines is None

    def test_a_response_cut_tree_has_none(self, monkeypatch: pytest.MonkeyPatch):
        # The last row is longer than the cut's note, so the cut drops it alone and the
        # note takes its line.
        snap = self._snap(_doc(buttons=(*_TOOLS, "x" * 300)))
        whole = render.render_tree(snap, text_limit=200)
        monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", len(whole) - 1)
        tree = render.render_tree(snap, text_limit=200)
        assert tree.shown is not None and len(tree.shown) == len(snap.elements) - 1
        assert len(str(tree).split("\n")) == len(str(whole).split("\n"))
        assert tree.lines is None

    #: A key's first and last lines, as the titles of two buttons next to each other.
    _KEY = (_pem("BEGIN", "RSA"), _pem("END", "RSA"))

    def _keyed(self) -> FakeNode:
        return _doc(buttons=("Bold", *self._KEY, *_TOOLS[3:]))

    def _body_lines(self, snap: Snapshot) -> "tuple[RenderedTree, int]":
        """*snap*'s tree, and how many lines its text has before the screenshot note."""
        tree = render.render_tree(snap, text_limit=200)
        note = render._render_image_note(snap)
        body = str(tree).removesuffix(f"\n\n{note}") if note else str(tree)
        return tree, len(body.split("\n"))

    def test_rows_redaction_joined_have_none(self):
        tree, count = self._body_lines(self._snap(self._keyed()))
        assert count == self._body_lines(self._snap(_doc()))[1] - 1
        assert tree.lines is None

    @pytest.mark.parametrize(
        "changes", [{"truncated": True}, {"depth_truncated": True}], ids=["budget", "depth"]
    )
    def test_a_cut_walk_a_join_makes_look_whole_has_none(self, changes: dict):
        # The cut's note adds the line the join took: only the walk's flags tell.
        tree, count = self._body_lines(self._snap(self._keyed(), **changes))
        assert count == self._body_lines(self._snap(_doc()))[1]
        assert tree.lines is None


class TestTheKey:
    def test_it_is_off_by_default_and_parsed_in_load(self, home: Path):
        from kiro_crew.config.loader import KiroCrewConfig

        assert KiroCrewConfig.load().computer_use.refresh_diff is False
        _config(home, refresh_diff=True)
        assert KiroCrewConfig.load().computer_use.refresh_diff is True

    @pytest.mark.parametrize("value", ["true", 1, "yes", None])
    def test_only_a_literal_true_turns_it_on(
        self, rd: ModuleType, home: Path, notes: FakeComputerUseBackend, value: object
    ):
        _config(home, refresh_diff=value)
        _whole(rd, _refreshed(_type("hello")))

    def test_an_unparsed_section_value_is_not_a_literal_true(
        self, rd: ModuleType, notes: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ):
        section = cu_service._config_section()
        monkeypatch.setattr(
            cu_service, "_config_section", lambda: replace(section, refresh_diff="true")
        )
        _whole(rd, _refreshed(_type("hello")))

    def test_only_the_macos_and_windows_drivers_declare_it(self):
        from kiro_crew.computer_use import linux_driver, macos_driver, windows_driver

        assert ComputerUseBackend.diffs_refresh is False
        assert macos_driver.MacOSBackend.diffs_refresh is True
        assert windows_driver.WindowsBackend.diffs_refresh is True
        assert linux_driver.LinuxBackend.diffs_refresh is False
        assert FakeComputerUseBackend.diffs_refresh is False


class TestTheLinesLiveOnTheWalksOwnEntry:
    def _shown(self, *, of: "Snapshot | None" = None, now: "float | None" = None):
        return cu_index.get_shared_index().shown(
            FAKE_FILES_APP.window_key, session_key=_SESSION, of=of, now=now
        )

    def test_lines_of_a_walk_a_later_one_replaced_are_not_kept(self, notes: FakeComputerUseBackend):
        first = _snap()
        _get_state()
        kept = self._shown()
        assert kept is not None
        cu_index.get_shared_index().remember(first, replace(kept, streak=9), session_key=_SESSION)
        assert self._shown() is kept

    def test_lines_of_another_walk_are_not_read_as_this_ones(self, notes: FakeComputerUseBackend):
        first = _snap()
        _get_state()
        assert self._shown(of=first) is None
        assert self._shown(of=_snap()) is not None

    def test_expired_lines_are_not_read(self, notes: FakeComputerUseBackend):
        assert self._shown(now=_snap().captured_at + 10**9) is None
        assert self._shown() is not None

    def test_a_walk_with_no_budget_keeps_no_lines(
        self, rd: ModuleType, notes: FakeComputerUseBackend
    ):
        from kiro_crew.computer_use import service as svc_module

        svc = svc_module.get_shared_service()
        snap = replace(_snap(), walk_budget=None)
        svc.index.put(snap, session_key=_SESSION)
        rd.keep(svc, snap, render.render_tree(snap, text_limit=500), session_key=_SESSION)
        assert self._shown() is None


class TestACompactionDropsTheShownLines:
    def _manager(self) -> SimpleNamespace:
        calls: list[tuple] = []

        async def fire(key, pct, *, success, outcome=None):
            calls.append((key, success))

        return SimpleNamespace(
            _compaction=SimpleNamespace(_fire_compact_callback=fire), calls=calls
        )

    @pytest.mark.parametrize("success", [True, False])
    def test_a_compaction_that_gave_headroom_drops_them(
        self, rd: ModuleType, notes: FakeComputerUseBackend, success: bool
    ):
        from kiro_crew.session_parts import turn_context

        manager = self._manager()
        asyncio.run(turn_context._fire_compact_callback(manager, _SESSION, 80.0, success=success))
        assert manager.calls == [(_SESSION, success)]
        shown = cu_index.get_shared_index().shown(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert (shown is None) is success

    def test_no_index_is_created_for_it(self):
        cu_index.reset_shared_index()
        cu_index.forget_shown(_SESSION)
        assert cu_index._shared_index is None
