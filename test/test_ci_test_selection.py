"""The verdict on a diff and the tests it leaves out (`scripts/ci_test_selection.py`)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ci_test_deps_project import FILES, SHAPES, SIZES, TESTS, Small, edit

from scripts import ci_test_deps_bundle as bundle
from scripts import ci_test_deps_select as engine
from scripts import ci_test_selection as cts

ON_WINDOWS = {"WINDOWS_PATHS": "false"}
#: The tests CI collects, file by file. Each took one second.
COLLECTED = {file: tests for file, tests in TESTS.items() if file.startswith("test/")}
SECONDS = sum(map(len, COLLECTED.values()))
SHAPE_TESTS = "test/test_shapes.py"
#: A part of it is selected by every diff.
STATE_TESTS = "test/test_state.py"
#: No rule selects them for a change of what one function of `SIZES` does.
UNREACHED = ["test/test_clock.py", "test/test_guards.py", "test/test_looks.py"]


class Case(Small):
    def score(
        self, files: dict[str, str | None], environment: dict[str, str] = ON_WINDOWS, **how: Any
    ) -> tuple[dict[str, Any], dict[str, cts.Chosen]]:
        head = self.project.commit(files, on=self.base)
        root = self.project.root
        return cts.run(self.record.path, root, self.base, head, environment=environment, **how)


@pytest.fixture(scope="module")
def case(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Case]:
    yield Case(tmp_path_factory.mktemp("selection"))


def test_the_verdict_sorts_every_test_file(case: Case) -> None:
    files = {
        **edit(SIZES, "size / 2", "size / 3"),
        **edit("test/test_pack.py", "def test_deep():", "def test_deep(): # why"),
        "test/test_new.py": "def test_new(): ...\n",
        "src/kiro_crew/new.py": "",
    }
    verdict, parts = case.score(files)
    mean = SECONDS / len(COLLECTED)
    timings = verdict.pop("timings")
    assert verdict == {
        "schema": cts.SCHEMA,
        "base": case.base,
        "head": case.project.git("rev-parse", "HEAD"),
        "bundle_commit": case.base,
        "verdict": "select",
        "reason": None,
        "tiers": {
            # Edited, and not in the record.
            "A": ["test/test_new.py", "test/test_pack.py"],
            # Reached; `test_always.py` and the new file's effect on `git ls-files` too.
            "B": ["test/test_always.py", "test/test_files.py", SHAPE_TESTS, STATE_TESTS],
            "G": UNREACHED,
        },
        "would_skip": UNREACHED,
        "partly": ["test/test_files.py", SHAPE_TESTS, STATE_TESTS],
        # 1, 1 and 2 tests of the files run in part, both tests of the two run whole, and the
        # new file, which counts as the average of the others.
        "would_run_share": pytest.approx((8 + mean) / (SECONDS + mean), abs=1e-3),
        "covered": {"added_test": 1, "added_source": 1},
        "unknown": {"new": 1},
        "windows": verdict["windows"],
    }
    assert set(timings) == {"load", "score", "modified_py"} and timings["modified_py"] == 2
    left = sorted(set(TESTS[SHAPE_TESTS]) - {"test_half"})
    found = parts["linux"][SHAPE_TESTS]
    assert found is not None
    assert sorted(found["skip"]) == left
    assert found["share"] == pytest.approx(1 / len(TESTS[SHAPE_TESTS]), abs=1e-3)


def test_windows_runs_more_and_not_what_it_never_collects(case: Case) -> None:
    # Linux does not collect this file: pytest looks at the case of a name there.
    upper = "test/Test_Upper.py"
    files = {**edit(SIZES, "size / 2", "size / 3"), upper: "def test_upper(): ...\n"}
    verdict, parts = case.score(files)
    assert "test/test_always.py" in verdict["tiers"]["B"]
    assert upper not in sum(verdict["tiers"].values(), [])
    block = verdict["windows"]
    assert (block["verdict"], block["reason"]) == ("select", None)
    assert block["partly"] == ["test/test_files.py", "test/test_pack.py", SHAPE_TESTS, STATE_TESTS]
    assert sorted(block["run"]) == sorted([*block["partly"], upper])
    on_windows, on_linux = parts["windows"][SHAPE_TESTS], parts["linux"][SHAPE_TESTS]
    other = parts["windows"]["test/test_pack.py"]
    assert on_windows is not None and on_linux is not None and other is not None
    # Two take another way on Windows, and one was skipped where the record was made.
    assert set(on_linux["skip"]) - set(on_windows["skip"]) == {"test_edge", "test_lift"}
    assert other["skip"] == ["test_deep"]
    # Of the seconds of what Windows collects; the new file counts as the average.
    collected = {file: len(tests) for file, tests in COLLECTED.items() if "always" not in file}
    total, mean = sum(collected.values()), sum(collected.values()) / len(collected)
    left = sum(len(part["skip"]) for part in parts["windows"].values() if part)
    running = sum(collected[file] for file in block["partly"]) - left
    share = (running + mean) / (total + mean)
    assert block["would_run_share"] == pytest.approx(share, abs=1e-3)
    # A diff that touches what Windows always tests in full, or an answer that is missing.
    for environment in ({"WINDOWS_PATHS": "true"}, {}):
        verdict, parts = case.score(files, environment)
        assert verdict["verdict"] == "select" and verdict["windows"]["verdict"] == "full"
        assert parts["windows"] == {}
    # Without the list of what Windows ignores, only Windows runs in full.
    verdict, _ = case.score({**files, cts.WINDOWS_IGNORED: None})
    assert verdict["verdict"] == "select"
    assert verdict["windows"]["verdict"] == "full"
    assert verdict["windows"]["reason"].startswith("FileNotFoundError")


def test_each_case_left_out_is_named() -> None:
    """A case that the record does not know must not go with the others of its test."""
    names = ["test_a[1]", "test_a[2]", "test_b[1]", "test_b[2]", "test_c", "C::test_d[x[y]]"]
    left = ["test_a[2]", "test_b[1]", "test_b[2]", "C::test_d[x[y]]"]
    assert cts.left_out(names, 0b010001) == left
    assert cts.left_out(names, 0b111111) == []


def test_a_file_runs_whole_when_leaving_tests_out_saves_little(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = edit(SIZES, "size / 2", "size / 3")
    saved = float(len(TESTS[SHAPE_TESTS]) - 1)
    monkeypatch.setattr(cts, "SAVED_SECONDS", saved)  # flake-ok: recorded seconds, no wait
    assert SHAPE_TESTS in case.score(files)[1]["linux"]
    monkeypatch.setattr(cts, "SAVED_SECONDS", saved + 0.1)  # flake-ok: recorded seconds, no wait
    verdict, parts = case.score(files)
    assert parts["linux"] == {} and {SHAPE_TESTS, STATE_TESTS} <= {*verdict["tiers"]["B"]}


def test_what_cannot_be_scored_is_a_full_verdict(case: Case, tmp_path: Path) -> None:
    def full(verdict: dict[str, Any], parts: dict[str, cts.Chosen]) -> str:
        assert verdict["verdict"] == verdict["windows"]["verdict"] == "full"
        assert verdict["would_run_share"] == 1.0 and not verdict["would_skip"] and not parts
        assert verdict["windows"]["reason"] == f"linux_full: {verdict['reason']}"
        return str(verdict["reason"])

    assert full(*case.score({"setup.cfg": ""})) == "setup.cfg changes how tests are run"
    assert full(*case.score({SHAPES: "def ("})) == f"{SHAPES} cannot be parsed"
    grow = edit(SIZES, "size * 2", "size * 3")
    late = case.score(grow, timeout=1e-9)  # flake-ok: no time at all is the case
    assert full(*late).startswith("TimeoutError")
    root = case.project.root
    missing = cts.run(tmp_path / "none.zip", root, case.base, "HEAD", environment={})
    assert full(*missing).startswith("FileNotFoundError")
    unknown = cts.run(case.record.path, root, case.base, "no-such-commit", environment={})
    assert full(*unknown).startswith("CalledProcessError")


def test_work_that_does_not_end_is_given_up() -> None:
    done = threading.Event()
    with pytest.raises(TimeoutError, match="within 0.01s"):
        cts.bounded(done.wait, 0.01)
    done.set()
    assert cts.bounded(lambda: 5, 30) == 5
    with pytest.raises(KeyError):
        cts.bounded(lambda: {}[1], 30)


def test_the_command_writes_both_files_and_never_fails(
    case: Case, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = case.project.commit(edit(SIZES, "size / 2", "size / 3"), on=case.base)
    arguments = ["--root", str(case.project.root), "--record", str(case.record.path)]
    arguments += ["--base", case.base, "--head", head]
    assert cts.main([*arguments, "--out", str(tmp_path / "verdict.json")]) == 0
    verdict = json.loads((tmp_path / "verdict.json").read_text(encoding="utf-8"))
    parts = json.loads((tmp_path / "parts.json").read_text(encoding="utf-8"))
    assert verdict["partly"] == sorted(parts["linux"]) == [SHAPE_TESTS, STATE_TESTS]
    assert "linux: select, would skip" in capsys.readouterr().out
    assert cts.main([*arguments, "--out", str(tmp_path / "none" / "verdict.json")]) == 0
    assert "cannot write the verdict" in capsys.readouterr().err


def test_the_suite_is_what_pytest_collects() -> None:
    """A file `SUITE` does not match would be left out of every selected run."""
    root = Path(cts.__file__).resolve().parents[1]
    setup = (root / "setup.cfg").read_text(encoding="utf-8")
    line = next(line for line in setup.splitlines() if line.startswith("testpaths"))
    for folder in line.partition("=")[2].split():
        for name in ("test_x.py", "below/test_x.py", "x_test.py"):
            assert cts.SUITE.fullmatch(f"{folder}/{name}")
    # pytest's own default: both forms.
    assert "python_files" not in setup
    for name in ("test_x.py", "below/x_test.py"):
        for known in (cts.SUITE, engine.TEST_FILE, bundle.TEST_FILE):
            assert known.fullmatch(f"test/{name}")
    assert not cts.SUITE.fullmatch("test/conftest.py")
    assert FILES.keys() > TESTS.keys()
