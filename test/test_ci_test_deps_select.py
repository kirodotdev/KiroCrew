"""Which tests a diff selects, rule by rule (`scripts/ci_test_deps_select.py`).

Each case commits one change on top of a small repository and names every test the change
must select. A rule that selects less would let a broken test pass; one that selects more
costs time, so both directions are pinned.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from ci_test_deps_project import FILES, SHAPES, SIZES, TESTS, Small, edit

from scripts import ci_test_deps_select as engine
from scripts import ci_test_map

#: Selected by every diff; the second is in the file of the first, which failed by itself.
ALWAYS = {"test_broken", "test_beside", "test_history", "test_unseen"}
EVERY = {test for tests in TESTS.values() for test in tests}


class Case(Small):
    def search(
        self, files: dict[str, str | None], base: str = "", seconds: float = 60
    ) -> tuple[engine.Selected, engine.Search | None]:
        """The selection for a commit of *files* on top of *base*."""
        base = base or self.base
        head = self.project.commit(files, on=base)
        return engine.select(self.record, self.project.root, base, head, seconds)

    def tests(self, selected: engine.Selected) -> set[str]:
        """The names of the tests, without those every diff selects."""
        assert selected.everything is None
        names = {
            name
            for file, bits in selected.tests.items()
            for bit, name in enumerate(self.record.ids(file)[0])
            if bits >> bit & 1
        }
        assert names >= ALWAYS
        return names - ALWAYS


@pytest.fixture(scope="module")
def case(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Case]:
    yield Case(tmp_path_factory.mktemp("select"))


#: Who imports `sizes`, a module that imports it, or one that imports that.
IMPORTS_SIZES = {
    *("test_area", "test_half", "test_edge", "test_count", "test_square", "test_sharp"),
    *("test_lift", "test_girth", "test_deep", "test_only_elsewhere", "test_level"),
}
RULES: dict[str, tuple[dict[str, str | None], set[str]]] = {
    "a function selects the tests that ran it": (
        edit(SIZES, "size / 2", "size / 3"),
        {"test_half"},
    ),
    "what an import computed with a function is changed with it": (
        edit(SIZES, "size * 2", "size * 3"),
        {"test_area"},
    ),
    "a constant selects what uses it, through another constant": (
        edit(SIZES, "SIDE = 2", "SIDE = 3"),
        {"test_area"},
    ),
    "a constant is found through the package that passes it on": (
        edit("src/kiro_crew/pack/inner.py", "1", "2"),
        # The second was skipped while recording: it runs when the rest of its file does.
        {"test_deep", "test_only_elsewhere", "test_level"},
    ),
    "a default selects the callers' tests": (
        edit(SHAPES, "def half():", "def half(size=4):"),
        {"test_half"},
    ),
    # `sharp` takes it off whatever it is given: a test that used no Square gave it another.
    "a class attribute selects its users and who lists the class": (
        edit(SHAPES, "corners = 4", "corners = 5"),
        {"test_count", "test_members", "test_sharp"},
    ),
    "a method that an operator calls selects who uses the class": (
        edit(
            SHAPES,
            "    sides = 4\n",
            "    sides = 4\n\n    def __bool__(self):\n        return False\n",
        ),
        {"test_members", "test_square", "test_sharp"},
    ),
    "a signature that takes what it refused selects who names the function": (
        edit(SIZES, "def shrink(size)", "def shrink(size=2)"),
        {"test_half", "test_edge", "test_lift"},
    ),
    "an attribute that its class lists at another place does too": (
        edit(SHAPES, "    corners = 4\n    sides = 4\n", "    sides = 4\n    corners = 4\n"),
        {"test_count", "test_members", "test_sharp"},
    ),
    "a field of a tuple selects who makes one, for it may be unpacked or counted": (
        edit("src/kiro_crew/pairs.py", "second: int = 2", "second: int = 2\n    third: int = 3"),
        {"test_pair"},
    ),
    "so does the default of one": (
        edit("src/kiro_crew/pairs.py", "second: int = 2", "second: int = 3"),
        {"test_pair"},
    ),
    "an import that a module did not have is tried by a file that imports the module": (
        edit("src/kiro_crew/pack/inner.py", "DEPTH", "import json\n\nDEPTH"),
        {"test_inner", "test_side", "test_level"},
    ),
    "a file that is gone tries nothing": (
        {
            **edit("src/kiro_crew/pack/inner.py", "DEPTH", "import json\n\nDEPTH"),
            "src/kiro_crew/pack/test_inner.py": None,
        },
        # The first two are its own tests.
        {"test_inner", "test_side", "test_tracked", "test_level"},
    ),
    "nor does one that imports the module in a function no test ran": (
        edit("src/kiro_crew/quiet.py", "SPARE", "import json\n\nSPARE"),
        {"test_sharp", "test_sharp_other"},
    ),
    "so is one in a conftest, by a file below it": (
        edit("src/kiro_crew/pack/conftest.py", "import pytest", "import json\n\nimport pytest"),
        {"test_inner", "test_side"},
    ),
    "and one of something that is gone": (
        {"src/kiro_crew/pack/inner.py": None},
        {
            *("test_deep", "test_only_elsewhere", "test_level"),
            *("test_inner", "test_side", "test_tracked"),
        },
    ),
    "a docstring selects who asks for it": (
        edit("src/kiro_crew/clock.py", "def now():\n", 'def now():\n    """The time."""\n'),
        {"test_now", "test_help"},
    ),
    "a statement that binds no name can change all of its file": (
        edit(SIZES, "SIDE = 2\n", "SIDE = 2\nregister(SIDE)\n"),
        IMPORTS_SIZES,
    ),
    "so can one that changes what the module did not make": (
        edit(SIZES, "SIDE = 2\n", "SIDE = 2\nglobals()['shrink'] = None\n"),
        IMPORTS_SIZES,
    ),
    "one in a package runs before each module of it": (
        edit("src/kiro_crew/pack/__init__.py", "DEPTH\n", "DEPTH\nregister(DEPTH)\n"),
        {
            *("test_inner", "test_side", "test_level"),
            *("test_deep", "test_only_elsewhere", "test_lift", "test_girth"),
        },
    ),
    "a new name selects who asks whether there is one": (
        edit(SIZES, "SIDE = 2\n", "SIDE = 2\nGIRTH = 8\n"),
        {"test_girth"},
    ),
    "one that hides a builtin selects who uses that": (
        edit(
            "test/looking.py",
            "def members",
            "def sorted(names):\n    return names\n\n\ndef members",
        ),
        {"test_members"},
    ),
    "a function no test ran selects nothing": (edit(SIZES, "return 3", "return 4"), set()),
    "who asks for words sees a file that comes to hold them": (
        edit("docs/guide.md", "guide", "seldom seen"),
        {"test_guide", "test_words"},
    ),
    "who asks for words sees a file that held them": (
        {"docs/words.md": "often heard\n"},
        {"test_words"},
    ),
    "who asks for words does not see a file with one of them": (
        {"docs/more.md": "seldom\n"},
        {"test_docs", "test_tracked"},
    ),
    "who asks for words looks only below its folder": (
        {"test/more.md": "seldom heard\n"},
        {"test_tracked"},
    ),
    "who asks for words reads what its file imports": (
        edit("src/kiro_crew/spoken.py", "1", "2"),
        {"test_words"},
    ),
    "who asks for words reads what it imports by a name it computes": (
        edit("src/kiro_crew/loaded.py", "1", "2"),
        {"test_words"},
    ),
    "a new name selects who looks at what the module is made of, through its facade": (
        edit("src/kiro_crew/part.py", "LIMIT = 1", "LIMIT = 1\nFLOOR = 0"),
        {"test_members", "test_signature", "test_names"},
    ),
    "so does another value": (
        edit("src/kiro_crew/part.py", "LIMIT = 1", "LIMIT = 2"),
        {"test_members", "test_signature", "test_names"},
    ),
    "and another signature": (
        edit("src/kiro_crew/part.py", "self, speed", "self, speed, gear"),
        {"test_members", "test_signature", "test_names"},
    ),
    "but not a body, which a look does not show": (
        edit("src/kiro_crew/part.py", "return speed", "return 2 * speed"),
        set(),
    ),
    "a comment or a move inside a file selects nothing": (
        edit(SIZES, "SIDE = 2", "# the side\n\n\nSIDE = 2"),
        set(),
    ),
    "a file selects the tests that read it": ({"docs/guide.md": "new\n"}, {"test_guide"}),
    "a new file selects who lists its directory, and who lists tracked files": (
        {"docs/new.md": "new\n"},
        {"test_docs", "test_tracked"},
    ),
    "so does the folder that comes with it, and who asked whether it was there": (
        {"docs/later/new.md": "new\n"},
        {"test_docs", "test_tracked", "test_whether"},
    ),
    "a removed file selects its readers too": (
        {"docs/guide.md": None},
        {"test_guide", "test_docs", "test_tracked", "test_whether"},
    ),
    "an edited test file selects all its tests": (
        edit("test/test_shapes.py", "pass", "assert True"),
        set(TESTS["test/test_shapes.py"]),
    ),
    "a script selects the tests that start programs in its directory": (
        {"scripts/start.sh": "false\n"},
        {"test_script"},
    ),
    "so does anything else there, which one of them may read": (
        {"scripts/table.txt": "1\n"},
        {"test_script", "test_tracked"},
    ),
    "a fixture of every test selects the tests that use what it names": (
        edit("test/conftest.py", "    forget(CLOCK)", "    forget(CLOCK)\n    yield"),
        {"test_now"},
    ),
    "one that names nothing selects every test": (
        edit("test/conftest.py", "return name", "return None"),
        EVERY - ALWAYS - {"test_inner", "test_side", "test_bare"},
    ),
    "a new fixture of every test selects the same way": (
        {
            "test/conftest.py": FILES["test/conftest.py"]
            + "\n\n@pytest.fixture(autouse=True)\ndef other():\n    forget('kiro_crew.sizes')\n"
        },
        {"test_half"},
    ),
    "so does one that only some tests asked for until now": (
        edit("test/conftest.py", "fixture\ndef sized", "fixture(autouse=True)\ndef sized"),
        {"test_half"},
    ),
    "whatever it is called": (
        edit(
            "test/conftest.py",
            "fixture\ndef pytest_sized",
            "fixture(autouse=True)\ndef pytest_sized",
        ),
        {"test_half"},
    ),
    "one in a package is for the tests below it": (
        {
            "src/kiro_crew/pack/conftest.py": FILES["src/kiro_crew/pack/conftest.py"]
            + "\n\n@pytest.fixture(autouse=True)\ndef other():\n    forget()\n"
        },
        {"test_inner", "test_side"},
    ),
    "if it names a module, for those that use the module or a fixture beside it": (
        {
            "src/kiro_crew/pack/conftest.py": FILES["src/kiro_crew/pack/conftest.py"]
            + "\n\n@pytest.fixture(autouse=True)\ndef other():\n    forget('kiro_crew.sizes')\n"
        },
        {"test_side"},
    ),
    "and if none of them uses it, for a few that try the fixture": (
        {
            "src/kiro_crew/bare/conftest.py": FILES["src/kiro_crew/bare/conftest.py"]
            + "\n\n@pytest.fixture(autouse=True)\ndef other():\n    forget('kiro_crew.sizes')\n"
        },
        {"test_bare"},
    ),
    "a name that is gone selects the tests that read a list with it": (
        edit(SIZES, "def shrink", "def reduce"),
        {"test_half", "test_edge", "test_lift", "test_names"},
    ),
}


@pytest.mark.parametrize("rule", RULES)
def test_a_change_selects_exactly_what_it_can_reach(case: Case, rule: str) -> None:
    files, expected = RULES[rule]
    assert case.tests(case.search(files)[0]) == expected


@pytest.mark.parametrize(
    "files,why",
    [
        ({"setup.cfg": "[tool:pytest]\n"}, "setup.cfg changes how tests are run"),
        ({"scripts/ci_fork_runner.py": ""}, "scripts/ci_fork_runner.py changes how tests are run"),
        ({SIZES: "def grow(:\n"}, f"{SIZES} cannot be parsed"),
    ],
)
def test_what_cannot_be_followed_runs_everything(
    case: Case, files: dict[str, str | None], why: str
) -> None:
    assert case.search(files)[0] == engine.Selected({}, why)


def test_a_file_that_becomes_a_program_runs_everything(case: Case) -> None:
    """Git calls it changed, and no text of it is."""
    git = case.project.git
    git("checkout", "-q", "--detach", case.base)
    git("update-index", "--chmod=+x", "docs/guide.md")
    tree = git("write-tree")
    git("update-index", "--chmod=-x", "docs/guide.md")
    head = git("commit-tree", tree, "-p", case.base, "-m", "change")
    selected, _ = engine.select(case.record, case.project.root, case.base, head)
    assert selected == engine.Selected({}, "docs/guide.md changes its mode")


def test_a_name_that_git_cannot_be_asked_for_runs_everything(case: Case) -> None:
    """`git cat-file --batch` takes one name a line."""
    with pytest.raises(engine.Everything, match="line break"):
        engine.Repository(case.project.root).texts(case.base, ["docs/a\nb.py"])


def test_a_search_without_an_end_runs_everything(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    grow, _ = RULES["what an import computed with a function is changed with it"]
    assert case.search(grow, seconds=0)[0].everything == "the search ran out of time"
    monkeypatch.setattr(engine, "MAX_IMPORT_USERS", 0)
    assert case.search(grow)[0].everything == "the import of 1 modules depends on the change"


def test_what_main_changed_since_the_record_is_read_from_the_base(case: Case) -> None:
    grow, before = RULES["what an import computed with a function is changed with it"]
    # Since the record, `use` calls `grow`, and a known test file has a new test that does.
    base = case.project.commit(
        {
            **edit("src/kiro_crew/user.py", "pack.DEPTH", "pack.DEPTH + sizes.grow(1)"),
            "test/test_clock.py": FILES["test/test_clock.py"]
            + "\n\ndef test_new():\n    from kiro_crew.sizes import grow\n\n    grow(1)\n",
        },
        on=case.base,
    )
    selected, _ = case.search(grow, base=base)
    assert case.tests(selected) == before | {"test_deep", "test_only_elsewhere"}
    # The record has no bit for the new test: the file is named with none, and runs for it.
    assert selected.tests["test/test_clock.py"] == 0


#: What main changed after the record was made, the diff, and the tests it selects.
SINCE: dict[str, tuple[dict[str, str | None], dict[str, str | None], set[str]]] = {
    "a test that main changed is not the one that was recorded": (
        edit("test/test_clock.py", "pass", "assert True"),
        {"docs/other.txt": ""},
        {"test_now", "test_docs", "test_tracked"},
    ),
    "nor is one whose table of cases main changed": (
        edit("test/test_files.py", "['docs']", "['docs', 'src']"),
        RULES["a function no test ran selects nothing"][0],
        {"test_docs"},
    ),
    "nor one that main no longer skips": (
        edit("test/test_pack.py", "@pytest.mark.skip\n", ""),
        RULES["a function no test ran selects nothing"][0],
        {"test_only_elsewhere"},
    ),
    "nor one of a class that main changed": (
        edit("test/test_files.py", "depth = 1", "depth = 2"),
        RULES["a function no test ran selects nothing"][0],
        {"TestFolders::test_deep_down"},
    ),
    "nor any of a file that main marked": (
        edit("test/test_pack.py", "import pytest\n", "import pytest\n\npytestmark = MARK\n"),
        RULES["a function no test ran selects nothing"][0],
        {"test_deep", "test_only_elsewhere"},
    ),
    "nor any of one that main no longer skips": (
        edit("test/test_pack.py", 'pytest.importorskip("json")\n', ""),
        RULES["a function no test ran selects nothing"][0],
        {"test_deep", "test_only_elsewhere"},
    ),
    "a comment in a test file is no change to a test": (
        edit("test/test_files.py", "PLACES =", "# Where the documents are.\nPLACES ="),
        RULES["a function no test ran selects nothing"][0],
        set(),
    ),
    "a file that main added is new to who lists its folder": (
        {"docs/new.md": "new\n"},
        {"docs/new.md": "other\n"},
        {"test_docs"},
    ),
    "nor is a function: what it called was not all it calls now": (
        edit(SHAPES, "sizes.shrink(4)", "sizes.shrink(0)"),
        RULES["a function no test ran selects nothing"][0],
        {"test_half"},
    ),
    "a test may go on to a function it went past, when main changed what it ran before": (
        edit(SIZES, "return size / 2", "return 0"),
        RULES["a function no test ran selects nothing"][0],
        {"test_half"},
    ),
    "or a name that uses": (
        edit(SIZES, "return size / 2", "return size / SIDE"),
        RULES["a function no test ran selects nothing"][0],
        {"test_half"},
    ),
    "or a file it read": (
        {"data/scale.txt": "0\n"},
        RULES["a function no test ran selects nothing"][0],
        {"test_half"},
    ),
    "or a constant of another file": (
        edit("src/kiro_crew/pack/inner.py", "1", "2"),
        RULES["a function no test ran selects nothing"][0],
        {"test_level"},
    ),
    "a fixture that main has every test run since is one of every test": (
        edit(
            "test/conftest.py",
            'fixture\ndef sized():\n    forget("kiro_crew.sizes")',
            "fixture(autouse=True)\ndef sized():\n    from kiro_crew.sizes import spare\n\n    spare()",
        ),
        RULES["a function no test ran selects nothing"][0],
        {"test_half"},
    ),
    "one in a test file is run by each test there": (
        edit(
            "test/test_clock.py",
            "def test_now",
            "import pytest\n\nfrom kiro_crew.sizes import spare\n\n\n"
            "@pytest.fixture(autouse=True)\ndef spared():\n    spare()\n\n\ndef test_now",
        ),
        RULES["a function no test ran selects nothing"][0],
        {"test_now"},
    ),
    "one that now names the changed file may read it": (
        edit("src/kiro_crew/user.py", "return pack.DEPTH", 'return open("docs/guide.md").read()'),
        RULES["a file selects the tests that read it"][0],
        {"test_guide", "test_deep", "test_only_elsewhere"},
    ),
    "or a folder that holds it": (
        edit("src/kiro_crew/user.py", "return pack.DEPTH", 'return list(ROOT / "docs")'),
        RULES["a file selects the tests that read it"][0],
        {"test_guide", "test_deep", "test_only_elsewhere"},
    ),
    "or looks for files with a name like it": (
        edit("src/kiro_crew/user.py", "return pack.DEPTH", 'return list(ROOT.rglob("*.md"))'),
        RULES["a file selects the tests that read it"][0],
        {"test_guide", "test_deep", "test_only_elsewhere"},
    ),
    "but not one that names another file or only says the word": (
        edit(
            "src/kiro_crew/user.py",
            "return pack.DEPTH",
            'return {"docs": "docs, guide.md"}, "docs-lint", ROOT / "docs" / "guide.mdx"',
        ),
        RULES["a file selects the tests that read it"][0],
        {"test_guide"},
    ),
}


@pytest.mark.parametrize("rule", SINCE)
def test_what_the_record_says_of_code_that_main_rewrote_is_not_enough(
    case: Case, rule: str
) -> None:
    since, files, expected = SINCE[rule]
    base = case.project.commit(since, on=case.base)
    assert case.tests(case.search(files, base=base)[0]) == expected


def test_a_clone_gets_every_old_text_in_one_request(case: Case, tmp_path: Path) -> None:
    """CI's checkout of the repository holds the texts of its head alone."""
    head = case.project.commit(
        {name: f"{text}\n\nADDED = 1\n" for name, text in FILES.items() if name.endswith(".py")},
        on=case.base,
    )
    for setting in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        case.project.git("config", setting, "true")
    clone = tmp_path / "clone"
    source = case.project.root.as_uri()
    case.project.git("clone", "-q", "--filter=blob:none", "--no-checkout", source, str(clone))
    case.project.git("-C", str(clone), "checkout", "-q", "--detach", head)

    def fetched() -> int:
        return len(list(clone.glob(".git/objects/pack/*.promisor")))

    before = fetched()
    selected, _ = engine.select(case.record, clone, case.base, head)
    assert case.tests(selected)
    assert fetched() == before + 1


def test_windows_adds_what_linux_could_not_show(case: Case) -> None:
    def both(files: dict[str, str | None]) -> tuple[set[str], set[str]]:
        selected, search = case.search(files)
        assert search is not None
        return case.tests(selected), case.tests(search.on_windows())

    # Every test skipped on Linux, and the callers that take another way on Windows: one asks
    # for the system itself, the other through a name the module bound to the answer.
    shrink, _ = RULES["a function selects the tests that ran it"]
    there = {"test_half", "test_edge", "test_lift", "test_only_elsewhere"}
    assert both(shrink) == ({"test_half"}, there)
    # A function no test ran on Linux: the tests of whoever names it.
    spare, _ = RULES["a function no test ran selects nothing"]
    assert both(spare) == (set(), {"test_half", "test_level", "test_only_elsewhere"})


def test_it_says_why_a_test_is_selected(case: Case) -> None:
    side, _ = RULES["a constant selects what uses it, through another constant"]
    _, search = case.search(side)
    assert search is not None
    (why,) = search.why("test/test_shapes.py::test_area")
    assert why.startswith("ran one of these")
    assert [why.find(part) for part in (f"{SHAPES} area", f"{SHAPES} AREA", f"{SIZES} SIDE")] == (
        sorted(why.find(part) for part in (f"{SHAPES} area", f"{SHAPES} AREA", f"{SIZES} SIDE"))
    )
    assert list(search.why("test/test_shapes.py::test_half")) == []


def test_every_file_that_decides_how_a_shard_runs_is_harness() -> None:
    """A change to one of these must not be tested by a part of the suite it chose itself."""
    root = Path(engine.__file__).resolve().parents[1]
    own = [
        path.relative_to(root).as_posix()
        for name in ("ci_test_deps_*.py", "ci_test_selection*.py", "ci_shard_retry*.py")
        for path in (root / "scripts").glob(name)
    ]
    assert len(own) > 8
    own += ["scripts/ci_file_shards.py", "scripts/ci/coverage_core.py"]
    for path in [*own, "conftest.py", ".github/workflows/ci.yml"]:
        assert engine.HARNESS.fullmatch(path), path
    assert not engine.HARNESS.fullmatch("test/conftest.py")


def test_the_command_prints_the_selection(
    case: Case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files, _ = RULES["a function selects the tests that ran it"]
    head = case.project.commit({**files, "test/test_new.py": ""}, on=case.base)
    monkeypatch.setattr(ci_test_map, "REPO_ROOT", case.project.root)
    asked = ["select", str(case.record.path), "--base", case.base, "--head", head]
    assert ci_test_map.main(asked) == 0
    out = capsys.readouterr().out
    assert "test/test_shapes.py 1\n" in out and "test/test_new.py new\n" in out
    gone = case.project.commit({**files, "test/test_shapes.py": None}, on=case.base)
    assert ci_test_map.main([*asked[:-1], gone]) == 0
    shown, told = capsys.readouterr()
    assert "test/test_shapes.py" not in shown
    counts = [int(line.split()[1]) for line in shown.splitlines()]
    assert told.startswith(f"{sum(counts)} of ") and f" in {len(counts)} files, " in told
    assert ci_test_map.main([*asked, "--why", "test/test_shapes.py::test_half"]) == 0
    assert capsys.readouterr().out.startswith("ran one of these")
    assert ci_test_map.main([*asked, "--why", "test/test_shapes.py::test_area"]) == 0
    assert capsys.readouterr().out == "nothing in the diff reaches it\n"
    for test, said in {
        "test/test_new.py::test_a": "the record does not know this file",
        "test/test_shapes.py::test_half[2]": "the record does not know this test: it runs when "
        "others of its file do, and one of them does",
        "test/test_clock.py::test_half": "the record does not know this test: it runs when "
        "others of its file do, and none of them does",
    }.items():
        assert ci_test_map.main([*asked, "--why", test]) == 0
        assert capsys.readouterr().out.startswith(said)
    harness = case.project.commit({"setup.cfg": ""}, on=case.base)
    assert ci_test_map.main([*asked[:-1], harness]) == ci_test_map.RUN_EVERYTHING
    assert capsys.readouterr().out == "run everything: setup.cfg changes how tests are run\n"
