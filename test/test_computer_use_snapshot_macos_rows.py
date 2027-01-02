"""The list of notes in Apple Notes is read in view only when its other rows are slow.

Notes builds a list row when it is read, so a walk that reads every row of a long list spends
its time limit there and never reaches the open note. What these tests pin: when that list is
read that way and when it is read whole; that every other list is read as if this did not
exist; that a row shows what a whole read of it shows; and that an index names the same row in a
later walk.
"""

from __future__ import annotations

import base64
import random
from dataclasses import replace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from redaction_verifier_corpus import LEAKS
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    macos_driver,
    macos_ffi,
    render,
    snapshot_macos,
    type_text_macos,
    walk_stop,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot, SnapshotRequest
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import aws_secret

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_NOTES = replace(_APP, bundle_id="com.apple.Notes")


def _row(fakes: _Fakes, *texts: str) -> int:
    cells = [{"role": "AXStaticText", "value": text} for text in texts]
    return _stage_element(fakes, {"role": "AXRow", "children": cells})


def _see(fakes: _Fakes, table: int, rows: list[int], attribute: str = "AXVisibleRows") -> None:
    fakes.ax.attrs[(table, attribute)] = fakes.new_array(rows)


def _within(fakes: _Fakes, role: str, *children: int) -> int:
    """An element of *role* that holds *children*, each of which names it as its parent."""
    parent = _stage_element(fakes, {"role": role})
    _put_in(fakes, parent, *children)
    return parent


def _put_in(fakes: _Fakes, parent: int, *children: int) -> None:
    _see(fakes, parent, list(children), "AXChildren")
    for child in children:
        fakes.ax.attrs[(child, "AXParent")] = parent


def _texts(records: "tuple[ElementRec, ...]") -> list[str]:
    return [rec.value for rec in records if rec.value]


def _read(app: AppRef = _NOTES, **budget: int) -> Snapshot:
    return render.cleaned(snapshot_macos.build_snapshot(app, _req(**budget)))


def _budget(snap: Snapshot) -> SnapshotRequest:
    """What the service keeps of a read for the walks that follow it."""
    return replace(_req(), rows=snap.rows)


class _Slow:
    """The clock moves on by what each look at a row takes: 6 ms, or what *secs* says."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = ManualClock()
        self.clock.install(monkeypatch, snapshot_macos)
        if hasattr(snapshot_macos, "item_list_macos"):
            self.clock.install(monkeypatch, snapshot_macos.item_list_macos)
        self.secs: dict[int, float] = {}
        #: Each read of a text attribute, in order.
        self.asked: list[tuple[int, str]] = []
        self.table = 0
        read = macos_ffi.ax_str

        def ax_str(element: int, name: str) -> str:
            # A walk asks who a row is twice, with nothing else in between: one look.
            looks_at_it = bool(self.asked) and self.asked[-1][0] == element
            self.asked.append((element, name))
            if name == "AXRole" and not looks_at_it:
                self.clock.advance(self.secs.get(element, 0.0))
            return read(element, name)

        monkeypatch.setattr(macos_ffi, "ax_str", ax_str)

    def take(self, rows: list[int], secs: float) -> None:
        self.secs.update(dict.fromkeys(rows, secs))

    def rows_asked(self) -> set[int]:
        return {element for element, _ in self.asked}


@pytest.fixture(name="slow")
def slow_fixture(monkeypatch: pytest.MonkeyPatch) -> _Slow:
    return _Slow(monkeypatch)


def _notes(
    fakes: _Fakes,
    slow: _Slow,
    lines: "list[tuple[str, ...]]",
    first: int,
    stop: int,
    *,
    role: str = "AXTable",
    around: "tuple[str, ...]" = ("AXScrollArea",),
) -> list[int]:
    """A window with a list of *lines*, in view from *first* to before *stop*, and an open note.
    The rows in view are quick, and so is the one on each side, which Notes builds ahead."""
    rows = [_row(fakes, *line) for line in lines]
    slow.take(rows, 0.56)
    slow.take(rows[max(first - 1, 0) : stop + 1], 0.006)
    held = slow.table = _stage_element(fakes, {"role": role, "title": "Items"})
    _see(fakes, held, rows, "AXRows")
    _see(fakes, held, rows, "AXChildren")
    _see(fakes, held, rows[first:stop])
    for one in around:
        held = _within(fakes, one, held)
    note = _stage_element(fakes, {"role": "AXTextArea", "value": "The open note"})
    window = _stage_window(fakes)
    _put_in(fakes, window, held, _within(fakes, "AXScrollArea", note))
    return rows


def _names(count: int) -> "list[tuple[str, ...]]":
    return [(f"Row {i}",) for i in range(count)]


def _named(*places: int) -> list[str]:
    return [*(f"Row {i}" for i in places), "The open note"]


class TestWhichWayTheListIsRead:
    def test_a_slow_one_gives_its_rows_in_view_and_then_the_open_note(
        self, fakes: _Fakes, slow: _Slow
    ):
        rows = _notes(fakes, slow, _names(40), 20, 24)
        started = slow.clock.monotonic()
        snap = _read()
        assert slow.clock.monotonic() - started < 5 * 0.56
        assert _texts(snap.elements) == _named(20, 21, 22, 23)
        assert [rec.index for rec in snap.elements] == list(range(len(snap.elements)))
        # Two rows are looked at to tell, and one more when one of them is quick.
        assert not {*rows[:20], rows[24], *rows[28:]} & slow.rows_asked()
        assert (snap.truncated, snap.walk_stop, snap.rows_unread) == (True, walk_stop.ROWS, 36)
        tree = render.render_tree(snap, text_limit=200)
        assert "[36 list rows that are scrolled out of view are not shown" in tree
        assert "out of view, not gone" in tree

    @pytest.mark.parametrize(
        ("shown", "out"),
        [(0.006, 0.006), (0.001, 0.04), (0.02, 0.15), (0.5, 0.56)],
        ids=["quick", "under a twentieth of a second", "not ten times", "slow anyway"],
    )
    def test_one_that_is_not_slow_is_read_whole(
        self, fakes: _Fakes, slow: _Slow, shown: float, out: float
    ):
        rows = _notes(fakes, slow, _names(8), 3, 5)
        slow.take(rows, out)
        slow.take(rows[3:5], shown)
        snap = _read()
        assert _texts(snap.elements) == _named(*range(8))
        assert (snap.truncated, snap.rows_unread, snap.rows) == (False, 0, None)

    @pytest.mark.parametrize(("quick", "whole"), [([25], False), ([25, 26], True)])
    def test_two_of_three_rows_have_to_be_slow(
        self, fakes: _Fakes, slow: _Slow, quick: list[int], whole: bool
    ):
        """One that was in view not long ago is quick still."""
        rows = _notes(fakes, slow, _names(40), 20, 24)
        slow.take([rows[at] for at in quick], 0.006)
        assert (_read().rows is None) is whole

    @pytest.mark.parametrize("why", ["all in view", "none named", "in two parts", "foreign"])
    def test_one_that_does_not_say_which_part_is_in_view_is_read_whole(
        self, fakes: _Fakes, slow: _Slow, why: str
    ):
        rows = _notes(fakes, slow, _names(8), 3, 5)
        slow.take(rows, 0.3)
        seen = {"all in view": rows, "none named": [], "in two parts": [rows[1], rows[4]]}
        _see(fakes, slow.table, seen.get(why, [_row(fakes, "Elsewhere")]))
        assert _texts(_read().elements) == _named(*range(8))

    def test_rows_past_the_child_cap_are_found(self, fakes: _Fakes, slow: _Slow):
        _notes(fakes, slow, _names(600), 580, 583)
        assert _texts(_read().elements) == _named(580, 581, 582)

    @pytest.mark.parametrize("first", [0, 6])
    def test_a_list_scrolled_to_an_end(self, fakes: _Fakes, slow: _Slow, first: int):
        _notes(fakes, slow, _names(8), first, first + 2)
        assert _texts(_read().elements) == _named(first, first + 1)

    def test_a_cut_in_the_list_is_told_as_any_other(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(12), 3, 9)
        slow.take(rows[5:6], 60.0)
        snap = _read()
        assert _texts(snap.elements) == ["Row 3", "Row 4"]
        assert (snap.walk_stop, snap.rows_unread) == (walk_stop.TIME, 6)


class TestEveryOtherListIsReadAsBefore:
    """The same slow list, where it is not the list of notes in Notes."""

    @pytest.mark.parametrize(
        ("bundle", "role", "around"),
        [
            ("com.apple.mail", "AXTable", ("AXScrollArea",)),
            ("com.microsoft.Outlook", "AXTable", ("AXScrollArea",)),
            ("com.apple.finder", "AXOutline", ("AXScrollArea",)),
            ("", "AXTable", ("AXScrollArea",)),
            ("com.apple.Notes", "AXOutline", ("AXScrollArea",)),
            ("com.apple.Notes", "AXTable", ()),
            ("com.apple.Notes", "AXTable", ("AXGroup",)),
            ("com.apple.Notes", "AXTable", ("AXTextArea", "AXScrollArea")),
            ("com.apple.Notes", "AXTable", ("AXScrollArea", "AXTextArea", "AXScrollArea")),
        ],
    )
    def test_the_snapshot_and_every_read_are_the_same(
        self,
        fakes: _Fakes,
        slow: _Slow,
        monkeypatch: pytest.MonkeyPatch,
        bundle: str,
        role: str,
        around: "tuple[str, ...]",
    ):
        app = replace(_APP, bundle_id=bundle)
        rows = _notes(fakes, slow, _names(12), 4, 7, role=role, around=around)
        got = _read(app)
        asked = list(slow.asked)
        slow.asked.clear()
        monkeypatch.setattr(snapshot_macos.item_list_macos, "ITEM_LISTS", frozenset())
        again = _read(app)
        assert repr(replace(got, captured_at=0)) == repr(replace(again, captured_at=0))
        assert _texts(got.elements) == _named(*range(12)) and set(rows) <= slow.rows_asked()
        if bundle != "com.apple.Notes" or role != "AXTable":
            assert asked == slow.asked


def _lines(name: str, *body: str) -> str:
    dashes = "-" * 5
    return "\n".join((f"{dashes}BEGIN {name}{dashes}", *body, f"{dashes}END {name}{dashes}"))


def _first_words(draw: random.Random) -> str:
    """The first words of a note, some of which are a credential or the start of one."""
    key = [base64.b64encode(draw.randbytes(48)).decode() for _ in range(4)]
    text = draw.choice(
        [
            *["Two weeks by train, then the boat.", "Milk, bread and a lamp"] * 3,
            _lines("PRIVATE" + " KEY", *key),
            "machine example.org login me password hunter2xyz9",
            "machine example.org\nlogin me\npassword hunter2xyz9",
            f"AKIA{'QX7LM2PW9ZZT4RVB'} {aws_secret()}",
            f"aws_access_key_id = AKIA{'QX7LM2PW9ZZT4RVB'}\naws_secret_access_key = {aws_secret()}",
            draw.choice([text for _, _, text, _ in LEAKS if len(text) < 6_000]),
        ]
    )
    text = text if draw.random() < 0.5 else text[: draw.randrange(20, 200)]
    return text if draw.random() < 0.5 else " ".join(text.split())


class TestWhatARowShows:
    @pytest.mark.parametrize("seed", range(60))
    def test_it_is_what_a_whole_read_of_the_same_rows_shows(
        self, fakes: _Fakes, slow: _Slow, seed: int
    ):
        """A note is an item of its own: what tells that a text of it is a credential is in it."""
        draw = random.Random(seed)
        title = ["Trip", "Wi-Fi password:", "Authorization: Bearer", "Server", "AWS"]
        notes = [
            (draw.choice([*title, _first_words(draw)]), "Yesterday", _first_words(draw))
            for _ in range(14)
        ]
        first = draw.randrange(0, 11)
        stop = first + draw.randrange(1, 4)
        _notes(fakes, slow, notes, first, stop)
        partial = _read()
        assert partial.rows_unread == 14 - (stop - first)
        _notes(fakes, slow, notes[first:stop], 0, stop - first)
        whole = _read()
        assert whole.rows is None and _texts(whole.elements) == _texts(partial.elements)


class TestAnIndexNamesTheSameRow:
    def _found(self, snap: Snapshot, index: int) -> "str | None":
        rec = snap.elements[index]
        with snapshot_macos.resolve_element(_NOTES, rec, _budget(snap)) as (element, found):
            assert (element is None) is (found is None)
            return None if found is None else found.value

    def test_after_a_scroll_and_when_the_app_is_quick_by_then(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(20), 8, 11)
        snap = _read()
        _see(fakes, slow.table, rows[2:5])
        slow.take(rows, 0.0)
        slow.asked.clear()
        assert [self._found(snap, rec.index) for rec in snap.elements] == [
            rec.value for rec in snap.elements
        ]
        assert not {*rows[:8], *rows[11:]} & slow.rows_asked(), "nothing is measured again"

    def test_a_fresh_read_decides_anew(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(20), 8, 11)
        snap = _read()
        assert _budget(snap).rows
        _see(fakes, slow.table, rows[2:5])
        slow.take(rows, 0.56)
        slow.take(rows[2:5], 0.006)
        again = snapshot_macos.build_snapshot(_NOTES, _budget(snap))
        assert _texts(again.elements) == _named(2, 3, 4)

    @pytest.mark.parametrize("change", ["fewer rows", "one row more", "title", "identifier"])
    def test_nothing_is_there_once_the_list_is_another_one(
        self, fakes: _Fakes, slow: _Slow, change: str
    ):
        rows = _notes(fakes, slow, _names(20), 8, 11)
        snap = _read()
        if change == "fewer rows":
            _see(fakes, slow.table, rows[:10], "AXRows")
        elif change == "one row more":
            _see(fakes, slow.table, [_row(fakes, "New"), *rows], "AXRows")
        else:
            name = "AXTitle" if change == "title" else "AXIdentifier"
            fakes.ax.attrs[(slow.table, name)] = fakes.new_string("Trash")
        ninth = next(rec.index for rec in snap.elements if rec.value == "Row 9")
        assert self._found(snap, ninth) is None

    def test_a_list_that_was_read_whole_stays_so(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(8), 3, 5)
        slow.take(rows, 0.0)
        snap = _read()
        slow.take(rows, 0.56)
        slow.take(rows[3:5], 0.006)
        last = snap.elements[-1]
        assert last.value == "The open note" and self._found(snap, last.index) == last.value

    def test_two_readings_for_typing_read_the_same_rows(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(20), 8, 11)
        snap = _read()
        before = type_text_macos._read_window(_NOTES, _budget(snap), "open")
        _see(fakes, slow.table, rows[2:5])
        slow.take(rows, 0.0)
        assert before == type_text_macos._read_window(_NOTES, _budget(snap), "open")
        assert before is not None and before.shown == 1

    def test_every_element_is_released(self, fakes: _Fakes, slow: _Slow):
        rows = _notes(fakes, slow, _names(20), 8, 11)
        snap = _read()
        before = len(fakes.heap.live)
        _read()
        for rec in snap.elements:
            self._found(snap, rec.index)
        slow.take(rows[9:10], 60.0)
        _read()
        _see(fakes, slow.table, rows[:10], "AXRows")
        kept = len(fakes.heap.live) - before
        self._found(snap, snap.elements[-1].index)
        assert (kept, len(fakes.heap.live) - before) == (1, 1), "only the array staged here"

    @pytest.mark.parametrize("first", ["in view only", "whole"])
    def test_a_refresh_that_decides_otherwise(self, fakes: _Fakes, slow: _Slow, first: str):
        """The refresh after an action takes the request kept of the read before it."""
        rows = _notes(fakes, slow, _names(20), 8, 11)
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        held: "SnapshotRequest | None" = _req()
        for way in (first, "whole" if first == "in view only" else "in view only", first):
            slow.take(rows, 0.0 if way == "whole" else 0.56)
            slow.take(rows[7:12], 0.0 if way == "whole" else 0.006)
            assert held is not None
            snap = svc.snapshot(_NOTES, held, session_key="s")
            held = snap.walk_budget
            assert (snap.rows is None) is (way == "whole")
            for rec in snap.elements:
                with snapshot_macos.resolve_element(_NOTES, rec, held) as (_, found):
                    assert found is not None and found.value == rec.value

    def test_the_service_keeps_the_decision_for_the_walks_that_follow(
        self, fakes: _Fakes, slow: _Slow
    ):
        _notes(fakes, slow, _names(20), 8, 11)
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        snap = svc.snapshot(_NOTES, _req(), session_key="s")
        assert snap.rows and snap.walk_budget is not None and snap.walk_budget.rows == snap.rows
        assert snap.image_path == ""
