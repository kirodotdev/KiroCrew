"""The record of the suite is what the recorder's parts say (`scripts/ci_test_deps_bundle.py`)."""

from __future__ import annotations

import json
import random
import zipfile
from pathlib import Path

import pytest
from ci_test_deps_project import Project, Used

from scripts import ci_test_deps_bundle as bundle
from scripts import ci_test_deps_facts as facts
from scripts import ci_test_map

PRODUCT = "src/kiro_crew/a.py"
#: How Python spells a file name with a byte that is no UTF-8.
NO_TEXT = "docs/\udcff.md"
FILES = {
    "src/kiro_crew/__init__.py": "",
    PRODUCT: "def run():\n    return [n for n in (lambda: [1])()]\n\n\nPICK = lambda: 1\n",
    "test/test_a.py": "def test_one(): ...\n",
    "test/test_b.py": "def test_two(): ...\n",
}
TESTS = {
    "test/test_a.py": {
        "test_one": Used(ran={PRODUCT: ["run"]}, seconds=2.5),
        "test_other[x]": Used(ran={PRODUCT: ["run"]}, usable=False),
        "test_left": Used(listed=["docs"], probed=["docs/later.md", NO_TEXT], skipped=True),
    },
    "test/test_b.py": {"test_two": Used(ran={PRODUCT: ["run"]}, programs=["git content"])},
}


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Project:
    made = Project(tmp_path_factory.mktemp("bundle") / "repository")
    made.commit(FILES)
    return made


@pytest.fixture(scope="module")
def record(project: Project) -> bundle.Record:
    return project.record(
        project.root.parent / "record.zip", TESTS, {PRODUCT: [("PICK", "listed", "docs", "")]}
    )


def named(record: bundle.Record, tests: bundle.TestSet) -> set[str]:
    return {
        f"{record.paths[file]}::{name}"
        for file, bits in tests.items()
        for bit, name in enumerate(record.ids(record.paths[file])[0])
        if bits >> bit & 1
    }


def test_the_record_answers_who_used_what(project: Project, record: bundle.Record) -> None:
    table = record.table(PRODUCT)
    assert table is not None
    a, b = "test/test_a.py::", "test/test_b.py::"
    assert named(record, table.ran("own", {"run"})) == {
        f"{a}test_one",
        f"{a}test_other[x]",
        f"{b}test_two",
    }
    assert named(record, record.unusable()) == {f"{a}test_other[x]"}
    assert named(record, record.skipped()) == {f"{a}test_left"}
    assert named(record, record.programs["git content"]) == {f"{b}test_two"}
    for missing in ("docs/later.md", NO_TEXT):
        later = record.table(missing)
        assert later is not None and named(record, later.probers()) == {f"{a}test_left"}
        assert later.readers() == {}
    tests, imports = record.directory("docs")
    assert named(record, tests) == {f"{a}test_left"} and imports == {PRODUCT: ["PICK"]}
    assert record.ids("test/test_a.py")[1] == [2.5, 1.0, 1.0]
    assert record.table("docs/none.md") is None and record.every_test("docs/none.md") == 0
    assert record.meta["commit"] == project.git("rev-list", "--max-parents=0", "HEAD")
    assert [record.meta[k] for k in ("test_files", "tests", "usable")] == [2, 4, 3]


def test_the_parts_of_a_file_run_in_slices_become_one(project: Project, tmp_path: Path) -> None:
    parts = tmp_path / "parts"
    for kind in ("tests", "imports"):
        (parts / kind).mkdir(parents=True)
    for number, names in enumerate((["a", "b"], ["c"], ["d", "e", "f"])):
        part = {
            "file": "test/test_a.py",
            "of": 6,
            "tests": [[name, 1.0, True, False] for name in names],
            # Every test of the slice read the guide; its first one also the other file.
            "own": {"read": {"docs/guide.md": {"*": [""]}, "docs/first.md": {"1": [""]}}},
            "guard": {},
        }
        (parts / "tests" / f"same-{number}.json").write_text(json.dumps(part), encoding="utf-8")
    for path in ("docs/guide.md", "docs/first.md"):
        project.commit({path: ""})
    bundle.build([parts], tmp_path / "record.zip", project.root, jobs=1)
    record = bundle.Record(tmp_path / "record.zip")
    read = {path: record.table(path) for path in ("docs/guide.md", "docs/first.md")}
    found = {path: named(record, table.readers()) for path, table in read.items() if table}
    first = {f"test/test_a.py::{name}" for name in "acd"}
    assert found == {
        "docs/guide.md": {f"test/test_a.py::{name}" for name in "abcdef"},
        "docs/first.md": first,
    }
    # The process of one slice died before it could write its part. The record would not say
    # that there are tests it does not know, so it does not have the file at all.
    (parts / "tests" / "same-1.json").unlink()
    bundle.build([parts], tmp_path / "less.zip", project.root, jobs=1)
    less = bundle.Record(tmp_path / "less.zip")
    assert not less.summary and less.meta["test_files"] == 0


def test_sets_of_tests_come_back_as_they_were_stored() -> None:
    drawn = random.Random(7)
    counts = [drawn.randint(1, 70) for _ in range(40)]
    tests = {n: drawn.getrandbits(counts[n]) | 1 for n in drawn.sample(range(40), 25)}
    rows: dict[str, set[int]] = {}
    for number, bits in tests.items():
        whole = bits == (1 << counts[number]) - 1
        rows.setdefault(bundle.ALL if whole else f"{bits:x}", set()).add(number)
    stored = json.loads(json.dumps(bundle.packed(rows)))
    assert bundle.unpacked(stored, counts) == tests


def test_a_function_is_known_by_its_line_whatever_it_is_called() -> None:
    found = facts.read(FILES[PRODUCT] + "\n\nclass C:\n    def run(self): ...\n")
    named = bundle.functions_of(found)
    assert named("1 run") == {"run"}
    # Code inside a function that has no name of its own is that function's.
    assert named("2 run.<locals>.<listcomp>") == named("2 run.<locals>.<lambda>") == {"run"}
    # A function the product put into another class and renamed (`kiro_crew._facade_compose`).
    assert named("1 Facade.run") == {"run"}
    assert named("9 C.run") == {"C.run"}
    # Code of no function: a lambda of the module, and the module itself.
    assert named("5 <lambda>") == named(bundle.MODULE) == {bundle.MODULE}
    assert bundle.functions_of(None)("3 f") == {"f"}


def test_a_record_that_knows_too_little_is_refused(
    project: Project,
    record: bundle.Record,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(ci_test_map, "REPO_ROOT", project.root)
    assert ci_test_map.main(["check", str(record.path)]) == 1
    refused, title, *files = capsys.readouterr().out.splitlines()
    assert refused == "only 3 of 4 tests have a usable record"
    assert files == ["- 4 s test/test_a.py: 1, such as test_other[x]"] and "whole" in title
    monkeypatch.setitem(record.meta, "usable", 4)
    assert bundle.check(record, project.root) is None
    monkeypatch.setitem(record.meta, "test_files", 1)
    assert bundle.check(record, project.root) == "only 1 of 2 test files were recorded"
    # A record of another format says nothing that this code may believe.
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("meta.json", json.dumps({**record.meta, "schema": 0}))
    with pytest.raises(ValueError, match="not a schema"):
        bundle.Record(other)
