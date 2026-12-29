"""Two runs' changes to one file, as the one entry Regenerate carries over.

A run records what it changed in one of several shapes: the whole file on both sides,
the replaced span alone, the lines around a large edit, a cut start of the file, no text
at all, and beside any but the first the ids of both whole sides in the snapshot store.
What two such entries become is asked here for every pair of shapes: only sides known
whole prove that the last run changed nothing or started where the first ended, and
anything less leaves the last run's entry as it is.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew.dashboard.chat_turn.file_changes import _MAX_SNAPSHOT, carried_file_changes
from kiro_crew.dashboard.session_files import change_blobs, latest_change

_A, _B, _C, _D = (letter * 64 for letter in "abcd")
_FAILED = {"truncated": True, "content_omitted": True, "omitted_reason": "unverified_write"}
_OLDER = {"truncated": True, "content_omitted": True, "omitted_reason": "older_turn"}
_BUDGET = {"truncated": True, "content_omitted": True, "turn_budget_chars": 400_000}


def _change(before: str, after: str, *ids: str, path: str = "/p/a.txt", **fields) -> dict:
    stored = dict(zip(("before_blob", "after_blob"), ids))
    return {
        "path": path,
        "before": before,
        "after": after,
        "before_fragment": False,
        **stored,
        **fields,
    }


def _legacy(before: str, after: str) -> dict:
    return {"path": "/p/a.txt", "before": before, "after": after}


def _row(*changes: dict) -> dict:
    return {"role": "assistant", "meta": {"file_changes": list(changes)}}


def _carried(first: dict, last: dict) -> list[dict]:
    return carried_file_changes([_row(first)], _row(last))["file_changes"]


#: The first run's entry: the file goes from ``one`` to ``two``, stored as _A and _B.
FIRST = {
    "whole": _change("one", "two"),
    "span": _change("on", "two", before_fragment=True),
    "windows": _change("one", "two", excerpt=True),
    "windows, ids": _change("one", "two", _A, _B, excerpt=True),
    "cut": _change("one", "two", truncated=True),
    "cut, ids": _change("one", "two", _A, _B, truncated=True),
    "span, ids": _change("on", "two", _A, _B, before_fragment=True),
    "left out, ids": _change("", "", _A, _B, **_BUDGET),
    "older turn": _change("", "", **_OLDER),
    "legacy": _legacy("one", "two"),
    "failed": _change("", "", **_FAILED),
}

#: The last run's entry, each with the letter of its column below.
LAST = {
    "a whole, starts at two": _change("two", "three"),
    "b whole, starts elsewhere": _change("other", "three"),
    "c whole, changes nothing": _change("two", "two"),
    "d two equal sides, stored empty": _change("", ""),
    "e span": _change("tw", "three", before_fragment=True),
    "f span that reads like the file": _change("two", "two", before_fragment=True),
    "g windows": _change("two", "three", excerpt=True),
    "h windows that read alike": _change("two", "two", excerpt=True),
    "i windows, ids start at B": _change("two", "three", _B, _C, excerpt=True),
    "j windows, ids start elsewhere": _change("two", "three", _D, _C, excerpt=True),
    "k cut, one id on both sides": _change("two", "two", _B, _B, truncated=True),
    "l cut, ids start at B": _change("two", "three", _B, _C, truncated=True),
    "m span, ids start at B": _change("tw", "three", _B, _C, before_fragment=True),
    "n left out, ids start at B": _change("", "", _B, _C, **_BUDGET),
    "o cut": _change("two", "three", truncated=True),
    "p left out": _change("", "", **_BUDGET),
    "q legacy": _legacy("two", "three"),
    "r legacy that reads alike": _legacy("two", "two"),
    "s failed": _change("", "", **_FAILED),
}

#: 1: the first run's entry stands. 2: the last run's stands. T: one entry, by its texts.
#: I: one entry, by its ids in the store. A column is the letter LAST names.
WANTED = {
    #                abcdefghijklmnopqrs
    "whole": "T211222222122222221",
    "span": "2211222222122222221",
    "windows": "2211222222122222221",
    "windows, ids": "22112222I21III22221",
    "cut": "2211222222122222221",
    "cut, ids": "22112222I21III22221",
    "span, ids": "22112222I21III22221",
    "left out, ids": "22112222I21III22221",
    "older turn": "2211222222122222221",
    "legacy": "2211222222122222221",
    "failed": "2222222222222222222",
}


def _pairs() -> list:
    assert set(WANTED) == set(FIRST)
    assert [name[0] for name in LAST] == list("abcdefghijklmnopqrs")
    return [
        pytest.param(first, last, wanted, id=f"{first}-{last}")
        for first, row in WANTED.items()
        for last, wanted in zip(LAST, row, strict=True)
    ]


@pytest.mark.parametrize(("first", "last", "wanted"), _pairs())
def test_two_entries_become_one_only_by_what_their_whole_sides_prove(
    first: str, last: str, wanted: str
) -> None:
    before, after = FIRST[first], LAST[last]
    [entry] = _carried(before, after)
    if wanted == "1":
        assert entry == before
    elif wanted == "2":
        assert entry == after
    elif wanted == "T":
        assert entry == {**after, "before": before["before"]}
    else:
        assert wanted == "I"
        # From the first run's start to the last run's end, and no text of either run
        # beside the ids: a text would name another side than its id does.
        assert change_blobs(entry) == (_A, _C)
        assert (entry["before"], entry["after"], entry["truncated"]) == ("", "", True)
        assert entry["snapshot_limit_chars"] == _MAX_SNAPSHOT
        assert not entry.get("content_omitted") and not entry.get("excerpt")


def test_the_final_text_shown_is_the_last_runs_when_its_span_reads_like_the_file() -> None:
    # ``abb`` is on disk; the rerun replaces every ``ab`` by ``a``. The replaced span and
    # the whole new file are both ``ab``, which is no proof that nothing changed.
    [entry] = _carried(_change("start", "abb"), _change("ab", "ab", before_fragment=True))
    assert entry["after"] == "ab"


#: Absolute on the machine that runs the test: a drive-less "/p" is not one on Windows.
_ROOT = os.path.abspath(os.sep + "p")
_PLAIN = os.path.join(_ROOT, "a.txt")


@pytest.mark.parametrize(
    "spelling",
    [
        os.path.join(_ROOT, ".", "a.txt"),
        pytest.param(
            _PLAIN.upper(),
            marks=pytest.mark.skipif(os.name != "nt", reason="letter case counts here"),
        ),
    ],
)
@pytest.mark.parametrize("which", ["first", "last"])
def test_two_spellings_of_one_file_are_one_entry(spelling: str, which: str) -> None:
    first, last = _change("one", "two", path=_PLAIN), _change("two", "three", path=_PLAIN)
    (first if which == "first" else last)["path"] = spelling
    [entry] = _carried(first, last)
    assert (entry["before"], entry["after"]) == ("one", "three")
    # Shown as the last run wrote it, and found by the Files tab under the one file.
    assert entry["path"] == last["path"]
    target = os.path.normpath(entry["path"])
    assert latest_change([_row(entry)], target, _ROOT) == entry


def test_a_dotdot_past_a_name_nobody_looked_at_stays_two() -> None:
    # "x" may be a link, so the text "x/.." does not prove which file this is.
    first = _change("one", "two", path=os.path.join(_ROOT, "x", "..", "a.txt"))
    assert len(_carried(first, _change("two", "three", path=_PLAIN))) == 2


def test_a_home_path_is_the_file_it_expands_to_and_an_account_is_not_looked_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    [entry] = _carried(
        _change("one", "two", path=str(tmp_path / "a.txt")), _change("two", "three", path="~/a.txt")
    )
    assert (entry["path"], entry["before"], entry["after"]) == ("~/a.txt", "one", "three")
    asked: list[str] = []
    expand = os.path.expanduser
    monkeypatch.setattr(os.path, "expanduser", lambda path: asked.append(path) or expand(path))
    entries = carried_file_changes([_row(_change("one", "two", path="~other/a.txt"))], _row())
    assert [entry["path"] for entry in entries["file_changes"]] == ["~other/a.txt"]
    assert "~other/a.txt" not in asked


def test_two_names_the_files_tab_keeps_apart_stay_two_entries() -> None:
    # A link is not followed there, so it is not followed here; nor is a relative path
    # read against a folder nobody named.
    first = _change("one", "two", path="/p/link/a.txt")
    assert len(_carried(first, _change("two", "three"))) == 2
    assert len(_carried(_change("one", "two", path="a.txt"), _change("two", "three"))) == 2
