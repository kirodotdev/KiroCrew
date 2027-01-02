"""A window's credentials are found in its whole texts, and its rows stay its own.

One key can lie over several rows, past the end of a long one, or in the middle of a text
that a reply cuts. The windows here are read by the three systems' own snapshot code over
their fake accessibility trees, in a tree that fits one reply and in one that does not.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import replace
from typing import Any, Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_atspi_tree import FRAME as ATSPI_FRAME
from test_computer_use_atspi_tree import entry
from test_computer_use_atspi_tree import frame as atspi_frame
from test_computer_use_atspi_tree import setup as atspi_setup
from test_computer_use_atspi_tree import walk as atspi_walk
from test_computer_use_snapshot_linux import APP as LINUX_APP
from test_computer_use_snapshot_linux import WIN as LINUX_WINDOW
from test_computer_use_windows_lookup_stop import _APP as WINDOWS_APP
from test_computer_use_windows_lookup_stop import _Node, _window, com_fixture  # noqa: F401

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import (
    credential_fields,
    policy,
    render,
    snapshot_linux,
    snapshot_macos,
)
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import (
    structured,
)
from kiro_crew.computer_use.types import (
    TRAIT_EDITABLE,
    AppRef,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import B64, github_classic, synth

# The macOS fakes replace ctypes.CDLL, so the shared handles are put back after each test.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_LIMIT = 500
_PROSE = "The river path is open again. "
_DASHES, _KIND = "-" * 5, "RSA PRIVATE" + " KEY"
_BEGIN, _END = f"{_DASHES}BEGIN {_KIND}{_DASHES}", f"{_DASHES}END {_KIND}{_DASHES}"
_BODY = [synth(64, B64, seed) for seed in range(6)]
#: ``read(texts)``: the snapshot of a window with a row for each text, one level down.
Read = Callable[[list[str]], Snapshot]


@pytest.fixture(name="read", params=["macos", "windows", "linux"])
def read_fixture(request: pytest.FixtureRequest) -> Read:
    monkeypatch = request.getfixturevalue("monkeypatch")
    budget = SnapshotRequest(max_nodes=1_000, max_depth=20, text_limit=_LIMIT, want_image=False)
    if request.param == "macos":
        fakes = request.getfixturevalue("fakes")

        def macos(texts: list[str]) -> Snapshot:
            _stage_window(fakes, children=[{"role": "AXStaticText", "value": t} for t in texts])
            return snapshot_macos.build_snapshot(_APP, _req(max_nodes=1_000))

        return macos
    if request.param == "windows":
        com = request.getfixturevalue("com")

        def windows(texts: list[str]) -> Snapshot:
            nodes = [_Node("Document", "", value=text) for text in texts]
            _window(com, _Node("Window", "Example", children=nodes), monkeypatch)
            return S.build_snapshot(WINDOWS_APP, budget)

        return windows

    def linux(texts: list[str]) -> Snapshot:
        paths = [f"/row/{i}" for i in range(len(texts))]
        rows = {path: entry(text) for path, text in zip(paths, texts)}
        clock = ManualClock(monotonic_start=1_000.0)
        _, client = atspi_setup(clock, {ATSPI_FRAME: atspi_frame(paths), **rows})
        walked = atspi_walk(client, text_limit=_LIMIT)
        snap, _refs = snapshot_linux.build_snapshot(
            LINUX_APP, LINUX_WINDOW, walked, budget, captured_at=1.0
        )
        return snap

    return linux


def _parts(lines: list[str]) -> set[str]:
    return {line[i : i + 10] for line in lines for i in range(0, len(line) - 9, 5)}


def _row_of(tree: str, index: int) -> str:
    return next(ln for ln in tree.split("\n") if ln.split()[:1] == [str(index)])


@pytest.mark.parametrize("filler", [3, 260], ids=["fits", "too-long"])
@pytest.mark.parametrize("ended", [True, False], ids=["whole", "without-its-last-line"])
def test_a_key_over_several_rows(read: Read, ended: bool, filler: int):
    """Its first line stands past the limit of a long row, so no cut shows it."""
    key = [_PROSE * 20 + _BEGIN + "\n" + _BODY[0], _BODY[1], _BODY[2], "\n".join(_BODY[3:])]
    rest = [f"Row {i} {_PROSE * 9}" for i in range(filler)]
    if ended:
        texts = [*rest, *key, _END, "The row after it"]
    else:
        texts = [*rest, *key]
    snap = read(texts)
    tree = render.render_tree(snap, text_limit=_LIMIT)
    assert sorted(part for part in _parts(_BODY) if part in tree) == []
    assert (tree.shown is None) is (filler == 3)
    # Every row that is shown is one line with its own index, role and frame.
    first = snap.elements[-len(texts)].index
    listed = [rec for rec in snap.elements if tree.shown is None or rec.index in tree.shown]
    rows = [ln for ln in tree.split("\n") if ln.split() and ln.split()[0].isdecimal()]
    assert [int(ln.split()[0]) for ln in rows] == [rec.index for rec in listed]
    for rec in listed:
        assert _row_of(tree, rec.index).split()[1] == rec.short_role
    if filler == 3:
        assert f'"Row 0 {_PROSE}' in _row_of(tree, first)
        assert "[REDACTED: credential]" in _row_of(tree, first + filler + 1)
        assert not ended or '"The row after it"' in tree
        # A row that has one text, or none, gets no second one.
        assert '" = "' not in tree


@pytest.mark.parametrize("filler", [0, 260], ids=["fits", "too-long"])
def test_a_key_without_its_last_line_in_one_text(read: Read, filler: int):
    """What stands before it stays, its short last line goes too."""
    text = "\n".join([_PROSE * 15, _BEGIN, *_BODY, "c2hvcnQ"])
    tree = render.render_tree(
        read([*[f"Row {i} {_PROSE * 9}" for i in range(filler)], text]), text_limit=_LIMIT
    )
    assert sorted(part for part in _parts(_BODY) if part in tree) == []
    assert "c2hvcnQ" not in tree
    if not filler:
        assert _PROSE.strip() in tree


@pytest.mark.parametrize("before", range(_LIMIT - 44, _LIMIT + 4, 6))
def test_a_token_across_the_limit(read: Read, before: int):
    token = github_classic()
    text = ("word " * 200)[:before] + " " + token + " " + _PROSE * 40
    tree = render.render_tree(read([text]), text_limit=_LIMIT)
    assert [i for i in range(4, len(token) - 8) if token[i : i + 8] in tree] == []


def test_a_name_that_starts_with_a_bracket_is_shown_and_cut_as_it_is(read: Read):
    tree = render.render_tree(read(["[Draft] " + _PROSE * 30]), text_limit=_LIMIT)
    assert '"[Draft] The river' in tree
    for limit in range(1, 9):
        assert f'"{"[Draft] T"[:limit].rstrip()}' in render.render_tree(
            read(["[Draft] The river"]), text_limit=limit
        )


class TestWindowsNames:
    """What tells two controls apart is the name UI Automation gives, and is not shown."""

    def _names(self, *names: str) -> _Node:
        return _Node("Window", "Example", children=[_Node("Button", name) for name in names])

    def test_a_reordered_list_of_two_redacted_names_is_refused(self, com: Any, monkeypatch: Any):
        first, second = (f"{_PROSE * 20}{github_classic(seed=seed)}" for seed in (1, 2))
        assert first != second
        budget = SnapshotRequest(text_limit=_LIMIT)
        _window(com, self._names(first, second), monkeypatch)
        snap = S.build_snapshot(WINDOWS_APP, budget)
        rec = snap.elements[0]
        with S.addressed(WINDOWS_APP, rec, budget) as same:
            assert com.node_of(same).name == first
        _window(com, self._names(second, first), monkeypatch)
        with S.addressed(WINDOWS_APP, rec, budget) as other:
            assert isinstance(other, DriverResult) and not other.ok
        tree = render.render_tree(snap, text_limit=2_000)
        assert first[-12:] not in tree and second[-12:] not in tree

    def test_two_long_names_that_differ_in_the_middle(self, com: Any, monkeypatch: Any):
        monkeypatch.setattr(credential_fields, "END", 1_000)
        first, second = (f"{_PROSE * 200}{word}{_PROSE * 200}" for word in ("one", "two"))
        _window(com, self._names(first), monkeypatch)
        budget = SnapshotRequest(text_limit=_LIMIT)
        rec = render.cleaned(S.build_snapshot(WINDOWS_APP, budget)).elements[0]
        with S.addressed(WINDOWS_APP, rec, budget) as same:
            assert com.node_of(same).name == first
        _window(com, self._names(second), monkeypatch)
        with S.addressed(WINDOWS_APP, rec, budget) as other:
            assert isinstance(other, DriverResult) and not other.ok

    def test_a_named_group_spends_a_level(self, com: Any, monkeypatch: Any):
        for name, listed in (("[Draft]", False), (" \r\n ", True)):
            inner = _Node("Group", name, children=[_Node("Button", "Deep")])
            _window(com, _Node("Window", "Example", children=[inner]), monkeypatch)
            snap = S.build_snapshot(WINDOWS_APP, SnapshotRequest(max_depth=1))
            assert ("Deep" in {rec.title for rec in snap.elements}) is listed, name


def _rows(*texts: str, **changes: object) -> Snapshot:
    app = AppRef(name="Example", pid=77, bundle_id="dev.example.app", window_id=9)
    recs = tuple(
        ElementRec(index=i, role="AXButton", title=text, depth=1, frame=(i, i, 9, 9))
        for i, text in enumerate(texts)
    )
    return replace(Snapshot(app=app, elements=recs, window_bounds=(0, 0, 900, 900)), **changes)


class TestTheSameTreeAsBefore:
    """A tree without a credential is written as it always was, to the byte."""

    def test_a_tree_that_fits(self):
        recs = (
            ElementRec(index=0, role="AXWindow", title="Notes", actions=("AXRaise",)),
            ElementRec(index=1, role="AXGroup", depth=1),
            ElementRec(
                index=2,
                role="AXTextArea",
                title="Body\nof  the note",
                value="Password: see the handbook\n\ttoken = none [Draft] <b>" + "x" * 60,
                actions=("AXPress", "AXShowMenu"),
                depth=2,
                enabled=False,
                traits=(TRAIT_EDITABLE,),
                focused=True,
                frame=(1.5, 2.4, 30, 40),
            ),
            ElementRec(index=3, role="Edit", title="Card number", secure=True, depth=2),
            ElementRec(index=4, role="AXImage", value="Same", title="Same", frame=(0, 0, 0, 0)),
        )
        snap = replace(
            _rows(), elements=recs, window_title='A "quoted"\ntitle', selected_text="two\nlines [x"
        )
        assert render.render_tree(snap, text_limit=54) == (
            "App=dev.example.app (pid 77)\n"
            'Window: "A "quoted" title", App: Example.\n'
            "\n"
            '0 window "Notes" [AXRaise]\n'
            "  1 group\n"
            '    2 textarea "Body of the note" = "Password: see the handbook token = none '
            '[Draft] <b>xxx…" [AXPress] (disabled) (editable) <focused> @ x=2,y=2 30x40\n'
            f"    3 edit {render.SECURE_PLACEHOLDER}\n"
            '4 image "Same"\n'
            "\n"
            f"{render.WINDOW_ORIGIN_NOTE.format(x=0, y=0, width=900, height=900)}\n"
            'Focus: element 2 (AXTextArea "Body of the note").\n'
            "Selected text: [two lines [x]"
        )

    @pytest.mark.parametrize("limit", range(1, 24))
    def test_a_cut_after_a_bracket(self, limit: int):
        text = "[Draft] <b> [REDUCE] x [R"
        assert f'0 button "{text[:limit]}…"' in render.render_tree(_rows(text), text_limit=limit)


class TestTheFinalPass:
    def test_a_match_that_joins_two_rows_takes_the_texts_and_no_row(self, monkeypatch: Any):
        """A match that needs the finished row, so nothing was taken out before."""
        real = policy.redact_result

        def joins(text: str) -> str:
            start, stop = text.find("alpha"), text.find('omega" @')
            return real(text if min(start, stop) < 0 else text[:start] + "[gone]" + text[stop:])

        monkeypatch.setattr(policy, "redact_result", joins)
        tree = render.render_tree(_rows("One", "alpha", "omega", "Four"), text_limit=_LIMIT)
        assert [ln.split()[-2:] for ln in tree.split("\n") if ln.startswith("  ")] == [
            [f"x={i},y={i}", "9x9"] for i in range(4)
        ]
        assert "alpha" not in tree and "Four" not in tree and "[REDACTED: credential]" in tree

    @pytest.mark.parametrize("rule", [r'api_key[":= ]+\S+', r'alpha" @[^\n]*\n\s+3'])
    def test_every_reader_loses_what_the_reply_loses(self, monkeypatch: Any, rule: str):
        """One rule matches a label with its value, one joins two lines of the tree."""
        real, found = policy.redact_result, re.compile(rule)
        monkeypatch.setattr(policy, "redact_result", lambda text: found.sub("[gone]", real(text)))
        snap = _rows("Save", "api_key", "alpha", "omega-9")
        key = replace(snap.elements[1], value="hunter2xyz")
        raw = replace(snap, elements=(snap.elements[0], key, *snap.elements[2:]))
        snap = render.cleaned(raw)
        tree = render.render_tree(snap, text_limit=_LIMIT)
        rows = " ".join(row.words + row.name for row in structured.export(snap).rows)
        refusals = " ".join(render.describe_record(rec) for rec in snap.elements)
        lost = "hunter2xyz" if "api_key" in rule else "omega-9"
        for said in (tree, rows, refusals):
            assert lost not in said
        assert ("Save" in rows) is ("api_key" in rule)
        known = [render.fingerprint(rec) for rec in snap.elements]
        assert known == [render.fingerprint(rec) for rec in raw.elements]

    def test_a_policy_that_knows_a_text_of_its_own(self, monkeypatch: Any):
        real = policy.redact_result
        monkeypatch.setattr(
            policy, "redact_result", lambda text: real(text).replace("badge-12345678", "[badge]")
        )
        for before in range(480, 502, 3):
            text = "w" * before + " badge-12345678 " + _PROSE * 20
            assert "badge" not in render.render_tree(_rows(text), text_limit=_LIMIT).replace(
                "[badge]", ""
            )

    def test_three_texts_of_which_one_goes_alone_too(self, monkeypatch: Any):
        real = policy.redact_result
        monkeypatch.setattr(
            policy,
            "redact_result",
            lambda text: real(text)
            .replace("Badge\nid-77\n4711", "[badge]")
            .replace("id-77", "[id]"),
        )
        tree = render.render_tree(_rows("Badge", "id-77", "4711", "Save"), text_limit=_LIMIT)
        assert "4711" not in tree and "id-77" not in tree and '"Save"' in tree

    @pytest.mark.parametrize("between", [1, 2, 5])
    def test_a_match_over_many_texts_of_which_one_goes_alone_too(
        self, monkeypatch: Any, between: int
    ):
        real = policy.redact_result
        rule = re.compile(r"Badge[\s\S]*?id-77[\s\S]*?4711|id-77")
        monkeypatch.setattr(policy, "redact_result", lambda text: rule.sub("[gone]", real(text)))
        texts = ["Save", "Badge", "id-77", *["Desk"] * between, "4711", "Save", "Desk 9"]
        tree = render.render_tree(_rows(*texts), text_limit=_LIMIT)
        assert "4711" not in tree and "id-77" not in tree
        assert '"Desk 9"' in tree and tree.count('"Save"') == 2

    @pytest.mark.parametrize("filler", [2, 300], ids=["fits", "too-long"])
    def test_a_policy_that_knows_two_rows_together(self, monkeypatch: Any, filler: int):
        """The row that names the badge may be left out, and its number still goes."""
        real = policy.redact_result
        monkeypatch.setattr(
            policy, "redact_result", lambda text: real(text).replace("Badge no.\n4711", "[badge]")
        )
        texts = [f"Row {i} {_PROSE * 9}" for i in range(filler)] + ["Badge no.", "4711", "Last"]
        snap = _rows(*texts)
        number = filler + 1
        elements = tuple(replace(rec, focused=rec.index == number) for rec in snap.elements)
        tree = render.render_tree(replace(snap, elements=elements), text_limit=_LIMIT)
        assert "4711" not in tree and f"{number} button" in tree
        assert filler == 300 or (f'"Row 0 {_PROSE}' in tree and '"Last"' in tree)

    def test_two_such_matches_leave_what_stands_between_them(self, monkeypatch: Any):
        real = policy.redact_result
        monkeypatch.setattr(
            policy,
            "redact_result",
            lambda text: real(text).replace("Badge\n4711", "[badge]").replace("Pin\n0815", "[pin]"),
        )
        tree = render.render_tree(
            _rows("Badge", "4711", "Save", "Cancel", "Pin", "0815"), text_limit=_LIMIT
        )
        assert '"Save"' in tree and '"Cancel"' in tree
        assert "4711" not in tree and "0815" not in tree

    def test_a_long_text_is_searched_at_both_ends(self, monkeypatch: Any):
        """A document of any size costs a bounded time, and no reply shows its middle."""
        sizes: list[int] = []
        real = policy.redact_result
        monkeypatch.setattr(
            policy, "redact_result", lambda text: sizes.append(len(text)) or real(text)
        )
        monkeypatch.setattr(credential_fields, "END", 32_000)
        snap = _rows(_PROSE * 20_000 + _BEGIN + "\n" + _BODY[0], _BODY[1])
        tree = render.render_tree(snap, text_limit=_LIMIT)
        assert _BODY[1][:12] not in tree and '"The river' in tree
        assert max(sizes) < 3 * credential_fields.END

    def test_a_key_over_the_titles_of_an_app_list(self):
        titles = [_PROSE * 9 + _BEGIN, *_BODY, _END]
        apps = tuple(
            AppRef(name=f"App {i}", pid=i, window_title=title) for i, title in enumerate(titles)
        )
        listed = render.render_apps(apps)
        assert sorted(part for part in _parts(_BODY) if part in listed) == []
        assert [f"[pid {i}]" in listed for i in range(len(apps))] == [True] * len(apps)


class TestEveryReaderGetsTheCleanText:
    """A walk is cleaned once, where it comes in, so no reader has the text of a key."""

    def _key(self, **changes: object) -> Snapshot:
        return _rows(_PROSE * 20 + _BEGIN, *_BODY, _END, "After", **changes)

    def test_the_first_line_of_a_text(self):
        """Read as the app gave it: at the start of a line a label names a password."""
        for text in ("password: hunter2xyzQ9", "docker login -u me -p hunter2xyzQ9 host.example"):
            assert "hunter2xyzQ9" not in render.render_tree(_rows(text), text_limit=_LIMIT), text

    @pytest.mark.parametrize("picked", ["hunter2xyzQ9", "2xyzQ9\nport: 80", "host: example"])
    def test_a_selection_of_what_was_taken_out(self, picked: str):
        text = "host: example\npassword: hunter2xyzQ9\nport: 80"
        snap = _rows(text, selected_text=picked)
        snap = replace(snap, elements=(replace(snap.elements[0], focused=True),))
        tree = render.render_tree(snap, text_limit=_LIMIT)
        assert "2xyzQ9" not in tree
        assert ("Selected text: [host: example]" in tree) is (picked == "host: example")

    def test_a_selection_whose_source_is_in_no_row(self):
        """The focused text can lie past the walk's budget: it is read with the selection."""
        token = github_classic()
        around = f"{_PROSE}{token} {_PROSE}"
        snap = _rows("Row", selected_text=token[:20], selected_from=around)
        assert token[4:16] not in render.render_tree(snap, text_limit=_LIMIT)
        snap = replace(snap, selected_text="The river")
        assert "Selected text: [The river]" in render.render_tree(snap, text_limit=_LIMIT)
        assert render.cleaned(snap).selected_from == ""

    def test_a_part_of_a_password_that_stands_elsewhere_too(self):
        text = "password: hunter2xyzQ9\n# hunter2 is a name"
        tree = render.render_tree(
            _rows(text, selected_text="hunter2", selected_from=text), text_limit=_LIMIT
        )
        assert "Selected text: [hunter2" not in tree

    @pytest.mark.parametrize("picked", ["hunter2xyzQ9", "The river path"])
    def test_a_selection_in_the_middle_of_a_very_long_text(self, picked: str):
        """The text it lies in is searched whole."""
        filler = "Nothing to see. " * 30_000
        text = f"{filler}\npassword: hunter2xyzQ9\n{_PROSE}\n{filler}"
        snap = _rows(text, github_classic(), selected_text=picked, selected_from=text)
        tree = render.render_tree(snap, text_limit=_LIMIT)
        assert (f"Selected text: [{picked}]" in tree) is (picked == "The river path")

    def test_a_selection_in_a_text_too_long_to_search_is_withheld(self, monkeypatch: Any):
        monkeypatch.setattr(credential_fields, "END", 1_000)
        snap = _rows("Row", selected_text="The river", selected_from=_PROSE * 200)
        assert "Selected text: [[REDACTED" in render.render_tree(snap, text_limit=_LIMIT)

    def test_a_selection_in_a_row_that_only_its_neighbours_give_away(self):
        """The row holds one line of a key, and is all the text the selection lies in."""
        line = _BODY[2]
        snap = self._key(selected_text=line[8:40], selected_from=line)
        assert line[10:30] not in render.render_tree(snap, text_limit=_LIMIT)

    def test_a_redacted_name_is_no_name_for_a_fast_run(self):
        """A button it may not press on its own would pass for another."""
        window = structured.export(render.cleaned(_rows(_BEGIN + _BODY[0], "Delete")))
        assert window.rows[1].name == "" and "Delete" not in window.rows[1].words

    def test_the_structured_title_is_the_one_shown(self):
        snap = self._key(window_title=_BEGIN + "\n" + _BODY[5])
        window = structured.export(render.cleaned(snap))
        assert _BODY[5][:12] not in window.title

    def test_the_structured_rows_and_a_refusal(self):
        snap = render.cleaned(self._key())
        window = structured.export(snap, frozenset(range(2, 9)))
        shown = "".join(row.words + row.name for row in window.rows)
        shown += "".join(render.describe_record(rec) for rec in snap.elements)
        assert sorted(part for part in _parts(_BODY) if part in shown) == []
        assert "After" in shown

    def test_an_element_is_still_known_by_its_own_name(self):
        raw = self._key()
        snap = render.cleaned(raw)
        assert snap.elements[1].title == snap.elements[2].title == credential_fields.WITHHELD
        known = [render.fingerprint(rec) for rec in snap.elements]
        assert known == [render.fingerprint(rec) for rec in raw.elements]
        assert len(set(known)) == len(known)
        assert all(line[:12] not in "".join(known[:1]) for line in _BODY)
        assert render.cleaned(snap) is snap

    def test_what_is_cached_has_a_bound(self):
        huge = _PROSE * 40_000
        snap = render.cleaned(_rows(huge, selected_text=huge))
        rec = snap.elements[0]
        assert max(map(len, (rec.title, snap.selected_text))) <= 20_001
        for spaces in range(3):
            text = f"{'x' * (19_998 + spaces)} {'word ' * 40}"
            assert '…"' in render.render_tree(_rows(text), text_limit=20_000), spaces
        padded = ("word" + " " * 40) * 3_000 + "end"
        assert 'word end"' in render.render_tree(_rows(padded), text_limit=20_000)
        assert len(render.fingerprint(rec)) < 200
        other = replace(_rows(huge + "!").elements[0])
        assert render.fingerprint(rec) != render.fingerprint(other)
        assert render.fingerprint(rec) == render.fingerprint(_rows(huge).elements[0])


def test_a_linux_key_that_starts_past_what_is_shown():
    """Of a long text its end is read too, so the key that starts there is known."""
    clock = ManualClock(monotonic_start=1_000.0)
    texts = [_PROSE * 2_000 + "\n" + _BEGIN, *_BODY]
    paths = [f"/row/{i}" for i in range(len(texts))]
    rows = {path: entry(text) for path, text in zip(paths, texts)}
    _, client = atspi_setup(clock, {ATSPI_FRAME: atspi_frame(paths), **rows})
    walked = atspi_walk(client, text_limit=_LIMIT)
    snap, _refs = snapshot_linux.build_snapshot(
        LINUX_APP, LINUX_WINDOW, walked, SnapshotRequest(text_limit=_LIMIT), captured_at=1.0
    )
    tree = render.render_tree(snap, text_limit=_LIMIT)
    assert _PROSE.strip() in tree
    assert sorted(part for part in _parts(_BODY) if part in tree) == []


@pytest.mark.parametrize("picked", ["half a token", "a word"])
def test_a_linux_selection_in_the_middle_of_a_long_text(picked: str):
    """What stands around it is read with it, on both sides."""
    clock = ManualClock(monotonic_start=1_000.0)
    token = github_classic()
    text = f"{_PROSE * 2_000}key {token} is old. {_PROSE * 2_000}"
    start = text.index(token) if picked == "half a token" else text.index("is old")
    row = entry(
        text,
        states={at.STATE_SHOWING, at.STATE_VISIBLE, at.STATE_FOCUSED},
        selection=(start, start + 20),
    )
    _, client = atspi_setup(clock, {ATSPI_FRAME: atspi_frame(["/row"]), "/row": row})
    walked = atspi_walk(client, text_limit=_LIMIT)
    assert walked.selected_text == text[start : start + 20]
    snap, _refs = snapshot_linux.build_snapshot(
        LINUX_APP, LINUX_WINDOW, walked, SnapshotRequest(text_limit=_LIMIT), captured_at=1.0
    )
    tree = render.render_tree(snap, text_limit=_LIMIT)
    assert token[4:16] not in tree
    assert ("is old. The river" in tree) is (picked == "a word")


class TestEveryTextThatLeaves:
    """One list of the texts of a snapshot that a model or a refusal can get.

    A rule matches the secret only as a line of the tree writes it. A new text field has to
    be put in :data:`_SENT`, where it is tested, or in :data:`_KEPT_HERE` with a reason.
    """

    _SECRET = "hunter2xyz"
    #: Field -> the line rule that finds the secret there and nowhere else.
    _SENT = {
        "Snapshot.app": r"App: \S*hunter2xyz\S*|App=\S*hunter2xyz\S*",
        "Snapshot.window_title": r'Window: "hunter2xyz[^"]*"',
        "Snapshot.selected_text": r"Selected text: \[hunter2xyz[^\]]*\]",
        "ElementRec.title": r'button "hunter2xyz[^"]*"',
        "ElementRec.value": r'"api_key" = "hunter2xyz[^"]*"',
        "ElementRec.actions": r"\[hunter2xyz\]",
        "ElementRec.role": r"\d hunter2xyz",
        "ElementRec.subrole": r"/hunter2xyz",
    }
    _KEPT_HERE = {
        "Snapshot.walk_stop": "a code of ours",
        "Snapshot.image_path": "a path of ours",
        "Snapshot.image_omitted": "a code of ours",
        "Snapshot.page_unseen": "a code of ours",
        "Snapshot.selected_from": "read for credentials and dropped",
        "Snapshot.walked_title": "for the target policy alone",
        "Snapshot.heading": "made from the app and the titles, tested as those",
        "Snapshot.elements": "its records' fields",
        "Snapshot.walked": "its records' fields, for comparing",
        "ElementRec.traits": "words of ours",
        "ElementRec.identity": "keys",
    }

    def _with(self, field: str) -> Snapshot:
        snap = _rows("Save", "api_key", "Last")
        rec, secret = snap.elements[1], self._SECRET
        changed: dict = {"actions": (secret,), "role": secret, "subrole": secret}
        name = field.partition(".")[2]
        if name == "app":
            return replace(snap, app=replace(snap.app, name=secret, bundle_id=secret))
        if field.startswith("Snapshot."):
            return replace(snap, **{name: f"{secret} of mine"})
        rec = replace(rec, focused=True, **{name: changed.get(name, f"{secret} of mine")})
        return replace(snap, elements=(snap.elements[0], rec, snap.elements[2]))

    @pytest.mark.parametrize("field", sorted(_SENT))
    def test_it_is_withheld_from_every_reader(self, monkeypatch: Any, field: str):
        raw = self._with(field)
        assert self._SECRET in render.render_tree(raw, text_limit=_LIMIT)
        real, rule = policy.redact_result, re.compile(self._SENT[field])
        monkeypatch.setattr(policy, "redact_result", lambda text: rule.sub("[gone]", real(text)))
        snap = render.cleaned(raw)
        window = structured.export(snap)
        said = [render.render_tree(snap, text_limit=_LIMIT), window.app, window.title]
        said += [render.describe_record(rec) for rec in snap.elements]
        said += [str(row) for row in window.rows]
        assert [text for text in said if self._SECRET in text] == []
        assert '"Last"' in said[0]

    @pytest.mark.parametrize("where", ["selected_text", "window_title"])
    @pytest.mark.parametrize("part", ["hunter2xyz", "ter2x", "hunter2xyz - Editor"])
    def test_a_part_of_a_withheld_row_goes_where_else_it_stands(
        self, monkeypatch: Any, where: str, part: str
    ):
        """The title of a note is its first line, and a row can be selected."""
        real = policy.redact_result
        rule = re.compile(r'"api_key" = "[^"]*"')
        monkeypatch.setattr(policy, "redact_result", lambda text: rule.sub("[gone]", real(text)))
        snap = _rows("Save", "api_key", **{where: part})
        key = replace(snap.elements[1], value=self._SECRET)
        snap = render.cleaned(replace(snap, elements=(snap.elements[0], key)))
        said = render.render_tree(snap, text_limit=_LIMIT) + structured.export(snap).title
        assert "ter2x" not in said and '"Save"' in said

    def test_every_text_field_is_on_one_of_the_lists(self):
        texts = {
            f"{kind.__name__}.{field.name}"
            for kind in (Snapshot, ElementRec)
            for field in dataclasses.fields(kind)
            if "str" in str(field.type) or "Ref" in str(field.type) or "Rec" in str(field.type)
        }
        assert texts == {*self._SENT, *self._KEPT_HERE}
        rows = {field.name for field in dataclasses.fields(structured.Row)}
        assert rows == {
            *("index", "role", "subrole", "words", "label", "held", "name", "actions"),
            *("traits", "enabled", "secure", "toggles", "on", "focused", "depth"),
        }, "a new field of a structured row needs its place in the test above"
