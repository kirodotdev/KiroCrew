"""The recorder notes what each test uses, and keeps the tests apart.

One inner session records a small repository with the real runner and tracer
(`scripts/ci_test_deps_record.py`, `scripts/ci_test_deps_trace.py`), its parts are merged,
and the cases read the record. They need `sys.monitoring` and a process per test, as the
recording run does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import conftest_floor_tmp
import pytest
from ci_shards_helpers import ended
from ci_test_deps_project import Project

from kiro_crew.platform_compat_kill import stdlib_run_killing_tree_on_timeout
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from scripts import ci_test_deps_bundle as bundle
from scripts import ci_test_deps_trace as trace

ROOT = Path(__file__).resolve().parents[1]
pytestmark = [
    pytest.mark.xdist_group("ci_test_deps_record"),  # or each worker records that suite itself
    pytest.mark.skipif(
        not sys.platform.startswith("linux") or sys.version_info < (3, 12),
        reason="the recording run is Linux with Python 3.12",
    ),
]

PRODUCT = "src/kiro_crew/a.py"
FILES = {
    "pytest.ini": "[pytest]\npythonpath = src\n",
    "docs/guide.md": "guide\n",
    "docs/imported.md": "3\n",
    "docs/marks.txt": "",
    "tools/say": "#!/bin/sh\n",
    "src/kiro_crew/__init__.py": "",
    PRODUCT: """
import dataclasses
import functools
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def parse(text):
    return int(text)


LIMIT = parse((ROOT / "docs/imported.md").read_text())


@functools.lru_cache
def cached():
    return slow()


def slow():
    return LIMIT


def guide():
    return (ROOT / "docs/guide.md").read_text()


def documents():
    return [path.name for path in (ROOT / "docs").iterdir()]


@dataclasses.dataclass
class Shape:
    sides: int = 4


def reset():
    pass


def renamed():
    return 1


renamed.__code__ = renamed.__code__.replace(co_name="other", co_qualname="Facade.other")
""",
    "test/conftest.py": """
import pytest

from kiro_crew import a


@pytest.fixture(autouse=True)
def reset_all():
    a.reset()
    yield
    a.reset()


@pytest.fixture
def wanted():
    return a.slow()


def pytest_collection_modifyitems(items):
    (a.ROOT / "docs/marks.txt").read_text()
""",
    "test/test_used.py": """
import dataclasses
import importlib
import os
import subprocess
import sys

import pytest

from kiro_crew import a

AT_IMPORT = a.documents()


def test_cached_first():
    assert a.cached() == 3


def test_cached_again():
    assert a.cached() == 3


def test_reads():
    a.guide()


def test_lists():
    a.documents()


def test_asks_whether():
    assert not os.path.exists(a.ROOT / "docs/later.md")
    assert not (a.ROOT / "docs/none").is_dir()
    assert (a.ROOT / "docs/guide.md").is_file()


def test_size():
    assert (a.ROOT / "docs/guide.md").stat().st_size == 6


def test_fields():
    dataclasses.fields(a.Shape)


def test_fixture(wanted):
    assert wanted == 3


def test_renamed():
    a.renamed()


def test_fork():
    pid = os.fork()
    if not pid:
        a.guide()
        os._exit(0)
    os.waitpid(pid, 0)


def test_programs():
    subprocess.run(["git", "log", "-1"], cwd=a.ROOT, check=True, capture_output=True)
    subprocess.run(["cat", "docs/guide.md"], cwd=a.ROOT, check=True, capture_output=True)


def test_asks():
    # The question is one of `test/source_corpus.py`, which looks through the files unseen.
    sys.audit("kirocrew.asked", str(a.ROOT), '[["docs"], [".md"], [["guide"]]]')
    sys.audit("kirocrew.asked", "/elsewhere", '[["."], [".md"], [["guide"]]]')
    sys.audit("kirocrew.unseen", True)
    a.guide()
    sys.audit("kirocrew.unseen", False)
    importlib.import_module("kiro_crew")


def test_untraced():
    subprocess.run([sys.executable, "-S", "-c", "0"], check=True)


def test_isolated():
    subprocess.run([sys.executable, "-I", "-S", "-c", "0"], check=True)


def test_isolated_and_told():
    subprocess.run([sys.executable, "-I", "-S", "-c", "0", str(a.ROOT / "docs")], check=True)


def test_of_the_repository():
    subprocess.run([str(a.ROOT / "tools/say")], cwd="/", check=True)


def test_called_by_a_path():
    called = [str(a.ROOT / "tools/say")]
    subprocess.run(called, executable="/bin/sh", cwd="/", check=True, stdin=subprocess.DEVNULL)


def test_told_the_root():
    subprocess.run(["ls", str(a.ROOT)], cwd="/", check=True, capture_output=True)
    subprocess.run([sys.executable, "-I", "-S", "-c", "0", str(a.ROOT)], cwd="/", check=True)


def test_another_python(tmp_path):
    (tmp_path / "python3").symlink_to(sys.executable)
    subprocess.run([str(tmp_path / "python3"), "-c", "0", str(a.ROOT / "docs")])


def test_fails():
    a.guide()
    assert False


@pytest.mark.skip
def test_skipped():
    pass


def test_dies():
    os._exit(3)
""",
}


def recorded(folder: Path) -> subprocess.CompletedProcess[str]:
    """Record the tests of the repository `r` in *folder* into `parts` there."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_", "CI_SHARD_RETRY", "KC_COV"))
    }
    env |= {
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT),
        "TMPDIR": str(folder),
        # Where a recording run keeps what its tests' processes say: not where the one that
        # may be recording this test does.
        trace.PROCESSES_ENV: str(folder / "processes"),
    }
    plugins = ("scripts.ci_fork_runner", "xdist", "scripts.ci_test_deps_record", "no:cacheprovider")
    return stdlib_run_killing_tree_on_timeout(
        [sys.executable, "-m", "pytest", *(word for name in plugins for word in ("-p", name))]
        + ["-n0", "--fork-workers=2", f"--test-deps-dir={folder / 'parts'}", "test"],
        cwd=folder / "r",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture(scope="module")
def record(tmp_path_factory: pytest.TempPathFactory) -> Iterator[bundle.Record]:
    folder = tmp_path_factory.mktemp("deps")
    project = Project(folder / "r")
    project.commit(FILES)
    (project.root / "tools/say").chmod(0o755)
    # A program is called like it, and who opens this one to read waits for a writer.
    os.mkfifo(project.root / "cat")
    done = recorded(folder)
    assert "2 failed, 19 passed, 1 skipped" in done.stdout, done.stdout + done.stderr
    assert not (folder / "processes").exists()
    bundle.build([folder / "parts"], folder / "record.zip", project.root, jobs=1)
    yield bundle.Record(folder / "record.zip")


def named(record: bundle.Record, found: bundle.TestSet) -> set[str]:
    names = record.ids("test/test_used.py")[0]
    assert set(found) <= {record.index["test/test_used.py"]}
    bits = found.get(record.index["test/test_used.py"], 0)
    return {name.removeprefix("test_") for bit, name in enumerate(names) if bits >> bit & 1}


def ran(record: bundle.Record, function: str, phase: str = "own") -> set[str]:
    table = record.table(PRODUCT)
    assert table is not None
    return named(record, table.ran(phase, {function}))


def test_a_test_is_recorded_with_the_functions_it_ran(record: bundle.Record) -> None:
    assert ran(record, "guide") == {"reads", "fork", "asks", "fails"}
    # One that reads what another test left in a cache would be missed when it changes.
    assert ran(record, "cached") == {"cached_first", "cached_again"}
    assert ran(record, "slow") == {"cached_first", "cached_again", "fixture"}
    # Called by another name than it was written with.
    assert ran(record, "renamed") == {"renamed"}


def test_what_every_test_runs_is_kept_apart(record: bundle.Record) -> None:
    everyone = {name.removeprefix("test_") for name in record.ids("test/test_used.py")[0]}
    assert ran(record, "reset") == set()
    # The process of one test died before it could say what it ran.
    assert ran(record, "reset", "guard") == everyone - {"skipped", "dies"}


def test_what_an_import_used_belongs_to_the_statement(record: bundle.Record) -> None:
    product, guide = record.table(PRODUCT), record.table("docs/imported.md")
    assert product is not None and guide is not None
    assert product.imports("ran", "parse") == {PRODUCT: ["LIMIT"]}
    assert guide.imports("read") == {PRODUCT: ["LIMIT"]}
    # The import of the test file counts for each of its tests.
    everyone = {name.removeprefix("test_") for name in record.ids("test/test_used.py")[0]}
    assert ran(record, "documents") == everyone


def test_files_directories_classes_and_programs_are_noted(record: bundle.Record) -> None:
    guide, product = record.table("docs/guide.md"), record.table(PRODUCT)
    script = record.table("tools/say")
    assert guide is not None and product is not None and script is not None
    # The size of a file is part of what it holds.
    assert named(record, guide.readers()) == {"reads", "fork", "programs", "fails", "size"}
    assert named(record, script.readers()) == {"of_the_repository", "called_by_a_path"}
    listed, _ = record.directory("docs")
    assert "lists" in named(record, listed)
    assert named(record, product.listed("own", "fields", "Shape")) == {"fields"}
    assert {use: named(record, who) for use, who in record.programs.items()} == {
        trace.GIT_CONTENT: {"programs"},
        trace.FOREIGN + "docs": {"programs"},
        trace.FOREIGN + "tools": {"of_the_repository", "called_by_a_path"},
        # Where it runs, or what it is told, is the whole repository.
        trace.FOREIGN + ".": {"programs", "told_the_root"},
        trace.UNTRACED: {"untraced", "isolated_and_told", "told_the_root", "another_python"},
    }


def test_who_asks_whether_a_path_is_there_is_noted(record: bundle.Record) -> None:
    for path in ("docs/later.md", "docs/none", "docs/guide.md"):
        table = record.table(path)
        # Not those who read the file, or list its folder: they see it go by that.
        assert table is not None and named(record, table.probers()) == {"asks_whether"}


def test_what_a_hook_reads_while_tests_are_collected_is_for_all_of_them(
    record: bundle.Record,
) -> None:
    marks = record.table("docs/marks.txt")
    everyone = {name.removeprefix("test_") for name in record.ids("test/test_used.py")[0]}
    assert marks is not None and named(record, marks.readers()) == everyone


def test_a_question_is_noted_and_not_what_was_looked_through(record: bundle.Record) -> None:
    guide, product = record.table("docs/guide.md"), record.table(PRODUCT)
    package = record.table("src/kiro_crew/__init__.py")
    assert guide is not None and product is not None and package is not None
    ((question, tests, modules),) = record.questions
    assert (question.places, question.shown()) == (("docs",), "guide")
    assert named(record, tests) == {"asks"} and not modules
    assert "asks" not in named(record, guide.readers())
    # What it can see of the modules it imports leaves no trace, so they count as read.
    assert named(record, product.readers()) == named(record, package.readers()) == {"asks"}


def test_a_test_without_a_sound_record_is_marked(record: bundle.Record) -> None:
    assert named(record, record.unusable()) == {"fails", "dies"}
    assert named(record, record.skipped()) == {"skipped"}
    assert all(seconds >= 0 for seconds in record.ids("test/test_used.py")[1])


def test_a_recording_has_the_machine_and_its_directory_to_itself(tmp_path: Path) -> None:
    import fcntl  # Windows imports this file too, to skip it.

    Project(tmp_path / "r").commit({"test/test_one.py": "def test_one(): ...\n"})
    (tmp_path / "processes").mkdir()
    other = os.open(tmp_path / "processes", os.O_RDONLY)
    fcntl.flock(other, fcntl.LOCK_EX)
    refused = recorded(tmp_path)
    os.close(other)
    assert "another recording runs on this machine" in refused.stderr
    first = recorded(tmp_path)
    assert first.returncode == 0, first.stdout + first.stderr
    again = recorded(tmp_path)
    assert "holds an earlier recording, which would stay in it" in again.stderr
    assert refused.returncode == again.returncode == pytest.ExitCode.USAGE_ERROR


def test_a_test_that_hangs_is_ended_with_what_it_started(tmp_path: Path) -> None:
    Project(tmp_path / "r").commit(
        {
            "test/conftest.py": (
                "from scripts import ci_test_deps_record\n\n"
                "ci_test_deps_record.TEST_SECONDS = 1.0\n"
            ),
            "test/test_hangs.py": """
import subprocess


def test_hangs():
    child = subprocess.Popen(["sleep", "60"])
    with open("started", "w") as out:
        out.write(str(child.pid))
    child.wait()


def test_after(): ...
""",
        }
    )
    done = recorded(tmp_path)
    assert "1 failed, 1 passed" in done.stdout, done.stdout + done.stderr
    assert "gave no result: ran over 1 s" in done.stdout
    pid = int((tmp_path / "r" / "started").read_text("utf-8"))
    wait_until(lambda: ended(pid))


def test_a_python_process_started_by_a_test_reports_to_it(tmp_path: Path) -> None:
    """As the `.pth` file has every Python do on the recording machine."""
    (tmp_path / "repository").mkdir()
    (tmp_path / "repository" / "used.py").write_text("def run(): ...\n\n\nrun()\n", "utf-8")
    (tmp_path / "keys").mkdir()
    directory = str(tmp_path / "keys")
    Path(trace.owner_file(directory, os.getpid())).write_text(str(tmp_path / "repository"), "utf-8")
    start = f"import sys; sys.path.insert(0, {str(ROOT)!r}); from scripts import ci_test_deps_trace"
    subprocess.run(
        [sys.executable, "-c", f"{start}; ci_test_deps_trace.attach({directory!r}); import used"],
        cwd=tmp_path / "repository",
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    found = trace.collect(directory, os.getpid())
    assert found == {("ran", "used.py", trace.MODULE), ("ran", "used.py", "1 run")}
    assert [path.name for path in (tmp_path / "keys").iterdir()] == [f"test-{os.getpid()}"]


def test_a_recording_run_that_a_test_starts_is_not_watched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its tracer and this one would take the same place in the interpreter."""
    monkeypatch.setattr(sys, "orig_argv", ["python", "-m", "pytest", "--test-deps-dir=parts"])
    monkeypatch.setattr(trace, "_owner", lambda _directory: pytest.fail("it was watched"))
    trace.attach("none")


@pytest.mark.parametrize(
    "command,use",
    [
        ("git log -1", trace.GIT_CONTENT),
        ("git -C docs status", trace.GIT_CONTENT),
        ("git ls-files -z", trace.GIT_FILES),
        ("git ls-files --stage", trace.GIT_CONTENT),
        ("git check-ignore -q build", trace.GIT_CONTENT),
        ("git rev-parse HEAD", None),
        ("git -c a=b config user.name", None),
        ("git -C /elsewhere log", None),
        # What a pytest session that a test starts asks at its two ends.
        (" ".join(["git", *conftest_floor_tmp._CHECKOUT_STATUS_ARGS]), None),
        ("git --git-dir=/elsewhere/.git log", None),
    ],
)
def test_a_git_command_is_judged_by_what_it_reads(command: str, use: str | None) -> None:
    assert trace._git_use(command.split(), "/repository", "/repository/") == use
