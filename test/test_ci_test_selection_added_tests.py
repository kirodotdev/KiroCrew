"""Contract tests for an added test file or module in the SHADOW selection.

`ci_test_map.select` takes a test file a diff adds as it takes one the diff
edits: the file runs, and nothing falls back for it. Pinned: that holds under
every test path and beside any other row; every other added path keeps the
fall-back; a test file that is deleted, renamed or copied keeps it too; and the
verdict counts the added test files under `covered`, which the miss ledger keeps.

A module the diff adds under `src/` selects the test files that need the files
of the diff importing it, read from the map's import record ("An added module"
in `ci_test_map.py`), and the verdict counts it under `covered`. The diff still
falls back when no module of it imports the added one, when an importer is
preloaded, when a file of it cannot be read, and with no record or no head.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts import ci_test_selection as cts
from scripts import ci_test_selection_ledger as ledger

ctm = cts.ctm
win = cts.windows
TESTS = {"test/test_a.py": 1, "test/test_gate.py": 1, "test/test_idle.py": 8}
MAP: dict[str, Any] = {"tests": TESTS, "files": {"src/kiro_crew/a.py": [0]}}
GUARD = ["test/test_gate.py"]
# One new test file under each path pytest collects.
NEW = [f"{root}new/test_added.py" for root in ctm.TESTPATHS]
NARROWED = ["", "M\tsrc/kiro_crew/a.py\n", "M\ttest/test_idle.py\n"]
FULL = ["M\tsetup.cfg\n", "M\ttest/conftest.py\n", "D\tsrc/kiro_crew/a.py\n"]


def _select(diff: str) -> Any:
    return ctm.select(ctm.parse_name_status(diff), MAP, GUARD)


@pytest.mark.parametrize("new", NEW)
@pytest.mark.parametrize("rest", NARROWED)
def test_an_added_test_file_runs_and_changes_nothing_else(rest: str, new: str) -> None:
    without = _select(rest)
    assert not without.full
    for diff in (rest + f"A\t{new}\n", f"A\t{new}\n" + rest):
        result = _select(diff)
        assert not result.full and result.reasons == []
        assert result.tests == sorted({*without.tests, new})
    # The same file edited is selected the same way.
    assert _select(rest + f"A\t{new}\n") == _select(rest + f"M\t{new}\n")


@pytest.mark.parametrize("rest", FULL)
def test_an_added_test_file_never_narrows_a_diff_that_falls_back(rest: str) -> None:
    assert _select(rest + f"A\t{NEW[0]}\n") == _select(rest)
    assert _select(rest).full


@pytest.mark.parametrize(
    "row",
    [
        # Added, and not a test file pytest collects.
        "A\tsrc/kiro_crew/new.py",
        "A\ttest/helpers_new.py",
        "A\ttest/conftest_new.py",
        "A\ttest/sub/conftest.py",
        "A\tscripts/test_added.py",
        "A\ttest/test_added.txt",
        # A test file whose status is not `added`.
        "D\ttest/test_idle.py",
        "R100\ttest/test_idle.py\ttest/test_moved.py",
        "C90\ttest/test_idle.py\ttest/test_copy.py",
        "T\ttest/test_idle.py",
    ],
)
def test_every_other_change_to_the_file_set_still_falls_back(row: str) -> None:
    for rest in NARROWED:
        result = _select(rest + row + "\n")
        assert result.full and result.tests == []
        assert any(reason.endswith(": file set changed") for reason in result.reasons)
    assert ctm.added_tests(ctm.parse_name_status(row)) == {}


BUNDLE: dict[str, Any] = {"schema": 1, "commit": "abc", **MAP, "cochange": {}}
# The head's test tree, which holds the files the diff adds.
UNIVERSE = sorted([*TESTS, *NEW])


def _score(diff: str) -> dict[str, Any]:
    return cts.score(
        ctm.parse_name_status(diff),
        BUNDLE,
        UNIVERSE,
        GUARD,
        skippable={"G"},
        narrow_reach_max=20,
        grep=lambda modules: set(),
    )


@pytest.mark.parametrize("count", [1, 2])
def test_the_verdict_counts_the_added_test_files_and_the_ledger_keeps_the_count(count: int) -> None:
    rest = "M\tsrc/kiro_crew/a.py\n"
    added = NEW[:count]
    before = _score(rest)
    after = _score(rest + "".join(f"A\t{path}\n" for path in added))
    assert after["verdict"] == "select" and before["covered"] == {}
    assert after["covered"] == {ctm.ADDED_TEST: count}
    # An added test file is tier A, is never skipped, and moves no other file's tier.
    assert set(after["tiers"]["A"]) == {*before["tiers"]["A"], *added}
    assert not set(added) & set(after["would_skip"])
    for tier in cts.TIERS[1:]:
        assert set(after["tiers"][tier]) == set(before["tiers"][tier]) - set(added)
    # With no row for it, the same file is one the map does not know: held, not skipped.
    assert set(added) <= set(before["tiers"]["F"]) and not set(added) & set(before["would_skip"])
    parsed = ledger.parse_verdict(json.dumps({"schema": 1, **after}))
    assert parsed is not None and parsed["covered"] == {ctm.ADDED_TEST: count}
    key = {"run": 1, "attempt": 1, "source": "1:b", "fork": False, "pr": 7}
    key.update(head="a" * 40, date="2026-11-20T12:00:00Z")
    held = ledger.run_rows(key, parsed, {}, set())[0]
    assert held["covered"] == {ctm.ADDED_TEST: count} and ledger.valid_row(held)


def test_a_full_verdict_and_an_edited_test_file_count_no_added_test() -> None:
    assert _score(f"M\tsetup.cfg\nA\t{NEW[0]}\n")["covered"] == {}
    assert _score("M\ttest/test_idle.py\n")["covered"] == {}


def test_the_windows_block_runs_an_added_test_file() -> None:
    diff = f"M\tsrc/kiro_crew/a.py\nA\t{NEW[0]}\n"
    bundle = {
        **BUNDLE,
        "built_at": "2026-11-20T12:00:00+00:00",
        "os_sensitive": {"src/kiro_crew/other.py": "W1"},
        "windows_targeting": ["test/test_idle.py"],
    }
    block = win.block(
        ctm.parse_name_status(diff),
        _score(diff),
        bundle,
        UNIVERSE,
        GUARD,
        added={},
        bucket=["**/*windows*"],
        ignored=set(),
        at=ledger.datetime.fromisoformat("2026-11-20T12:00:00+00:00"),
        score=lambda part: _score("".join("\t".join([s, *ps]) + "\n" for s, ps in part)),
    )
    assert block["verdict"] == "select" and set(block["run"]) == {NEW[0], *GUARD}


# An import record: test_a and hub.py import a.py, test_idle imports hub.py, the
# conftest of test/sub/ imports c.py (which test_gate runs), and boot.py was
# imported before the tests.
EDGES: dict[str, Any] = {
    "schema": 1,
    "tests": {"test/sub/test_s.py": 1, **TESTS},
    "files": {"src/kiro_crew/a.py": [1], "src/kiro_crew/boot.py": [3], "src/kiro_crew/c.py": [2]},
    "import_edges": {
        "src/kiro_crew/hub.py": ["src/kiro_crew/a.py"],
        "test/sub/conftest.py": ["src/kiro_crew/c.py"],
        "test/test_a.py": ["src/kiro_crew/a.py"],
        "test/test_idle.py": ["src/kiro_crew/hub.py"],
    },
    "preloaded": ["src/kiro_crew/boot.py"],
    "cochange": {},
}
ADD = "A\tsrc/kiro_crew/new.py\n"
EDIT = "M\tsrc/kiro_crew/a.py\n"
# The head text of each file a test does not give its own.
HEADS = {"src/kiro_crew/new.py": "X = 1\n", "src/kiro_crew/new2.py": "Y = 2\n"}
NEED = {"test/test_a.py", "test/test_idle.py"}
NO_MODULE = "no module of the diff imports it"


def _added(diff: str, heads: dict[str, str], test_map: dict[str, Any] = EDGES) -> Any:
    return ctm.added_module_tests(ctm.parse_name_status(diff), test_map, {**HEADS, **heads}.get)


@pytest.mark.parametrize(
    ("module", "text"),
    [
        ("src/kiro_crew/new.py", "from kiro_crew import new\n"),
        ("src/kiro_crew/new.py", "import kiro_crew.new as n\n"),
        ("src/kiro_crew/new.py", "from . import new\n"),
        ("src/kiro_crew/new.py", "from .new import thing\n"),
        ("src/kiro_crew/new.py", "def f():\n    from kiro_crew.new import thing\n"),
        # Importing a submodule imports its package.
        ("src/kiro_crew/pkg/__init__.py", "from kiro_crew.pkg.mod import thing\n"),
    ],
)
def test_each_import_of_an_added_module_makes_its_file_an_importer(module: str, text: str) -> None:
    heads = {module: "", "src/kiro_crew/a.py": text}
    assert _added(f"A\t{module}\n{EDIT}", heads) == {module: NEED}


def test_an_added_module_selects_the_tests_that_need_its_importer() -> None:
    diff = ctm.parse_name_status(ADD + EDIT)
    added = _added(ADD + EDIT, {"src/kiro_crew/a.py": "from kiro_crew import new\n"})
    result = ctm.select(diff, EDGES, GUARD, added=added)
    assert not result.full and set(result.tests) == NEED | set(GUARD)
    # test_idle needs a.py only through the import record; a.py's own link is test_a.
    for reach, tier in ((20, "B"), (1, "C")):
        verdict = cts.score(
            diff,
            EDGES,
            sorted(EDGES["tests"]),
            GUARD,
            skippable={"G"},
            narrow_reach_max=reach,
            grep=lambda modules: set(),
            added=added,
        )
        assert verdict["verdict"] == "select" and verdict["covered"] == {ctm.ADDED_SOURCE: 1}
        assert "test/test_idle.py" in verdict["tiers"][tier]
        assert verdict["would_skip"] == ["test/sub/test_s.py"]


def test_an_added_module_reaches_through_an_added_importer_and_a_conftest() -> None:
    diff = ADD + "A\tsrc/kiro_crew/new2.py\nM\tsrc/kiro_crew/c.py\n"
    heads = {
        "src/kiro_crew/new.py": "from . import new2\n",
        "src/kiro_crew/c.py": "import kiro_crew.new\n",
    }
    # new2.py's importer is new.py, an added module, whose importer is c.py.
    need = {"test/sub/test_s.py", "test/test_gate.py"}
    assert _added(diff, heads) == {"src/kiro_crew/new.py": need, "src/kiro_crew/new2.py": need}


@pytest.mark.parametrize(
    ("rows", "heads", "reason"),
    [
        (EDIT, {"src/kiro_crew/a.py": "import kiro_crew.newer\n"}, NO_MODULE),
        ("", {}, NO_MODULE),
        # Only a test imports it: a loader may find it on disk by name.
        ("A\ttest/test_new.py\n", {"test/test_new.py": "import kiro_crew.new\n"}, NO_MODULE),
        ("M\tsrc/kiro_crew/boot.py\n", {"src/kiro_crew/boot.py": "from . import new"}, "preloaded"),
        (EDIT, {"src/kiro_crew/a.py": "def broken(:\n"}, "src/kiro_crew/a.py cannot be read"),
        (EDIT, {}, "src/kiro_crew/a.py cannot be read or parsed"),
    ],
)
def test_an_added_module_falls_back_with_no_module_importing_it_or_an_unknown_one(
    rows: str, heads: dict[str, str], reason: str
) -> None:
    added = _added(ADD + rows, heads)
    result = ctm.select(ctm.parse_name_status(ADD + rows), EDGES, GUARD, added=added)
    assert result.full and len(result.reasons) == 1
    assert result.reasons[0].startswith("A src/kiro_crew/new.py: ") and reason in result.reasons[0]


def test_without_an_import_record_or_a_head_an_added_module_is_a_changed_file_set() -> None:
    heads = {"src/kiro_crew/a.py": "from kiro_crew import new\n"}
    bare = {k: v for k, v in EDGES.items() if k != "preloaded"}
    assert _added(ADD + EDIT, heads, bare) == {}
    for added in ({}, None):
        result = ctm.select(ctm.parse_name_status(ADD + EDIT), EDGES, GUARD, added=added)
        assert result.reasons == ["A src/kiro_crew/new.py: file set changed"]
    # A helper added to a built-in app's test folder is a test helper, not a module.
    for folder in ("tests", "container_tests"):
        helper = f"src/kiro_crew/apps/builtins/app/{folder}/helpers_x.py"
        assert _added(f"A\t{helper}\n{EDIT}", {"src/kiro_crew/a.py": "import x\n"}) == {}
    # A table of the wrong shape is corrupt, so the scorer gives `full`, never a smaller reach.
    for table, bad in (("import_edges", {"src/kiro_crew/a.py": "test/a.py"}), ("preloaded", [1])):
        with pytest.raises(ValueError, match=table):
            cts.check_tables({**EDGES, table: bad})
