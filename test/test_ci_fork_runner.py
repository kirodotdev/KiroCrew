"""Every test file runs in its own forked process, and no result is lost when one dies.

The cases run real inner pytest sessions on a scratch tree. Most outcomes come
from ONE session that holds every kind of file at once, because that is also
what the runner has to get right: a file that dies, hangs or collects something
else must not change what the files beside it report.
"""

from __future__ import annotations

import errno
import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET  # nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from ci_shards_helpers import ended

from kiro_crew.platform_compat_kill import stdlib_run_killing_tree_on_timeout
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from scripts import ci_fork_runner as RUNNER

ROOT = Path(__file__).resolve().parents[1]

# Written by hand: what the plan would read from the weights file, and a short wait for a hung child.
CONFTEST = """
import os, threading, time
import pytest
from scripts import ci_fork_runner

ci_fork_runner.HANG_GRACE = 1.0
ci_fork_runner.read_weights = lambda: {
    name: 45.0 if name in ("test_sliced.py", "test_unstable.py") else 1.0 for name in os.listdir()
}
made = []


@pytest.fixture(scope="session")
def once(tmp_path_factory):
    made.append(os.getpid())
    return tmp_path_factory.getbasetemp()


def pytest_fork_parent_ready(session):
    assert threading.active_count() == 1
    with open("parent-ready", "a") as out:
        out.write(f"{os.getpid()} ")


def pytest_sessionfinish(session):
    if "test_plugin_breaks.py" in {item.path.name for item in session.items}:
        raise RuntimeError("a plugin broke at the end")


def pytest_fork_child_started(session, worker, run):
    with open("children", "a") as out:
        out.write(f"{os.getpid()} {worker} {run}\\n")
"""
FILES = {
    "conftest.py": CONFTEST,
    "test_ok.py": """
import os, sys, warnings
import pytest

sys.left_behind = True


@pytest.mark.parametrize("n", [1, 2, 3])
def test_n(n, once):
    assert once.name == os.environ["PYTEST_XDIST_WORKER"].join(["popen-", ""])


def test_looks_like_an_xdist_worker(request, once):
    from conftest import made

    assert made == [os.getpid()]
    worker = request.config.workerinput["workerid"]
    assert worker == os.environ["PYTEST_XDIST_WORKER"] and worker.startswith("gw")
    assert os.environ["PYTEST_XDIST_WORKER_COUNT"] == "4"


def test_warns():
    warnings.warn("said in a child", UserWarning)


@pytest.mark.slow
def test_left_out():
    raise AssertionError("deselected")
""",
    "test_outcomes.py": """
import sys
import pytest


def test_fails():
    print("printed by the failing test")
    assert 1 == 2


@pytest.mark.skip(reason="not today")
def test_skipped():
    pass


@pytest.mark.xfail(strict=True)
def test_expected_to_fail():
    assert False


@pytest.fixture
def broken():
    yield
    raise RuntimeError("teardown broke")


def test_teardown(broken):
    pass


def test_does_not_see_the_other_file():
    assert not hasattr(sys, "left_behind")
""",
    "test_skipped_file.py": """
import pytest

pytest.skip("whole file", allow_module_level=True)
""",
    "test_import_error.py": "raise RuntimeError('import broke')\n",
    "test_dies_at_import.py": "import os\nos._exit(7)\n",
    # What it starts is not below it any more when it dies, so only the environment tells whose it is.
    "test_exits.py": """
import os, subprocess, sys, time


def test_before():
    pass


def test_exits():
    command = [sys.executable, "-c", "import time; time.sleep(600)"]
    child = subprocess.Popen(command, start_new_session=True)
    with open("started-by-the-dead", "w") as out:
        out.write(str(child.pid))
    os._exit(3)


def state(pid):
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().rpartition(")")[2].split()[0]
    except OSError:
        return "gone"


def test_after():
    with open("started-by-the-dead") as pid:
        helper = pid.read()
    while state(helper) not in ("Z", "gone"):
        time.sleep(0.01)
""",
    "test_killed_each_time.py": """
import os, signal
import pytest


@pytest.mark.parametrize("n", range(5))
def test_killed(n):
    os.kill(os.getpid(), signal.SIGKILL)
""",
    # pytest-timeout's alarm cannot end it, as it cannot end a test stuck in C.
    "test_hangs.py": """
import signal, subprocess, sys, time
import pytest


@pytest.mark.timeout(0.5)
def test_hangs():
    signal.signal(signal.SIGALRM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open("started-by-the-hung", "w") as out:
        out.write(str(child.pid))
    while True:
        time.sleep(1)


def test_after():
    pass
""",
    "test_sliced.py": """
import os
import pytest


@pytest.mark.parametrize("n", range(10))
def test_part(n):
    with open("parts", "a") as out:
        out.write(f"{n} {os.getpid()}\\n")
""",
    "test_unstable.py": """
import os
import pytest


@pytest.mark.parametrize("n", [str(os.getpid())])
def test_differs(n):
    pass
""",
    "test_plugin_breaks.py": """
def test_passes():
    with open("plugin-breaks", "a") as out:
        out.write("ran ")
""",
    "test_garbage.py": """
def test_writes_on_the_link(request):
    link = request.config.pluginmanager.getplugin("ci-fork-runner-link")
    link.sock.sendall(b"\\x00\\x00\\x00\\x04oops")
    import time
    time.sleep(60)
""",
    **{f"test_group_{name}.py": """
import time
import pytest


@pytest.mark.xdist_group("shared")
@pytest.mark.parametrize("n", range(3))
def test_alone(n):
    began = time.monotonic()
    time.sleep(0.05)
    with open("intervals", "a") as out:
        out.write(f"{began} {time.monotonic()} {__name__}\\n")
""" for name in "ab"},
}
#: The tests whose process died. As under xdist, no phase of theirs reports it: it is an error.
DIED = {
    "test_exits::test_exits",
    "test_hangs::test_hangs",
    "test_garbage::test_writes_on_the_link",
    *(f"test_killed_each_time::test_killed[{n}]" for n in range(3)),
}

pytestmark = [
    pytest.mark.xdist_group("ci_fork_runner"),  # or each worker runs that one session itself
    pytest.mark.skipif(not RUNNER.supported(), reason="the fork runner is for Linux"),
    pytest.mark.timeout(3 * FALLBACK_TIMEOUT_SECS),
]


def run(
    root: Path, files: dict[str, str], *args: str, **env_extra: str
) -> subprocess.CompletedProcess[str]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\nmarkers =\n  slow\n  xdist_group\n", "utf-8")
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_", "CI_SHARD_RETRY", "KC_COV"))
        # With these set, pytest's summary repeats each message in full.
        and name not in ("CI", "BUILD_NUMBER")
    }
    env |= {
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT),
        "COVERAGE_FILE": str(root / ".coverage"),
        "TMPDIR": str(root),
        **env_extra,
    }
    base = ["-p", "scripts.ci_fork_runner", "-p", "xdist", "-p", "no:cacheprovider", "-n0"]
    return stdlib_run_killing_tree_on_timeout(
        [sys.executable, "-m", "pytest", *base, "--fork-workers=4", "--junitxml=junit.xml", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def outcomes(root: Path) -> dict[str, str]:
    """``file::test`` to its outcome, and a file that could not be collected to ``error``."""
    found: dict[str, str] = {}
    # nosemgrep: python.lang.security.use-defused-xml-parse.use-defused-xml-parse -- pytest just wrote it
    for case in ET.parse(root / "junit.xml").getroot().iter("testcase"):
        name = f"{case.get('classname')}::{case.get('name')}".removeprefix("::")
        kinds = [child.tag for child in case if child.tag in ("failure", "error", "skipped")]
        outcome = kinds[0] if kinds else "passed"
        if name not in found or found[name] == "passed":
            found[name] = outcome
        elif outcome != "passed" and found[name] != outcome:
            found[name] += f"+{outcome}"
    return found


@pytest.fixture(scope="module")
def everything(tmp_path_factory):
    root = tmp_path_factory.mktemp("everything")
    # Hypothesis reads every report the terminal holds when the run ends, in each process.
    plugins = ["-p", "pytest_timeout", "--timeout=30", "-p", "_hypothesis_pytestplugin"]
    plugins += ["-p", "scripts.ci_pytest_progress", "--ci-progress-dir=progress"]
    result = run(root, FILES, *plugins, "-m", "not slow", "-rA")
    return SimpleNamespace(
        root=root, code=result.returncode, out=result.stdout + result.stderr, by=outcomes(root)
    )


def test_each_test_has_its_own_outcome(everything):
    by = everything.by
    assert everything.code == 1, everything.out
    assert by["test_outcomes::test_fails"] == "failure"
    assert [name for name, outcome in by.items() if outcome == "failure"] == [
        "test_outcomes::test_fails"
    ]
    assert DIED <= {name for name, outcome in by.items() if outcome == "error"}, everything.out
    for name in (
        *(f"test_ok::test_n[{n}]" for n in (1, 2, 3)),
        "test_ok::test_looks_like_an_xdist_worker",
        "test_ok::test_warns",
        "test_outcomes::test_does_not_see_the_other_file",
        *(f"test_sliced::test_part[{n}]" for n in range(10)),
        *(f"test_group_{file}::test_alone[{n}]" for file in "ab" for n in range(3)),
    ):
        assert by[name] == "passed", f"{name}: {by.get(name)}\n{everything.out}"
    assert by["test_outcomes::test_skipped"] == "skipped"
    assert by["test_outcomes::test_expected_to_fail"] == "skipped"
    assert by["test_outcomes::test_teardown"] == "error"
    assert "test_ok::test_left_out" not in by
    assert "printed by the failing test" in everything.out
    assert "said in a child" in everything.out


def test_a_file_that_cannot_be_collected_fails_the_run(everything):
    assert "import broke" in everything.out
    assert "the process importing this file died: it exited with 7" in everything.out
    assert "whole file" in everything.out


def test_the_tests_beside_one_that_kills_its_process_still_run(everything):
    by = everything.by
    assert by["test_exits::test_before"] == by["test_exits::test_after"] == "passed"
    assert by["test_hangs::test_after"] == "passed"
    assert "The process running this test died: it exited with 3." in everything.out
    assert "it sent nothing for longer than twice the test's timeout" in everything.out
    assert "it sent something that is not a report" in everything.out


def test_what_a_killed_test_started_is_killed_with_it(everything):
    pid = int((everything.root / "started-by-the-hung").read_text())
    wait_until(lambda: ended(pid))


def test_a_run_that_stops_early_ends_its_fixtures_and_leaves_no_process(tmp_path):
    files = {
        # As a shell does for a run in the background.
        "conftest.py": "import signal\n\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n",
        "test_fails.py": """
import os, time

def test_fails():
    while not os.path.exists("started"):
        time.sleep(0.01)
    assert False
""",
        "test_waits.py": """
import atexit, os, signal, subprocess, sys
import pytest

@pytest.fixture(scope="module")
def helper():
    forked = os.fork()  # its environment is still the one of the whole run
    while not forked:
        signal.pause()
    command = [sys.executable, "-c", "import time; time.sleep(600)"]
    child = subprocess.Popen(command, start_new_session=True)
    with open("pids", "w") as out:
        out.write(f"{child.pid} {forked}")
    yield child
    os.kill(os.getpid(), signal.SIGINT)  # as Ctrl-C sends it too, from the terminal
    open("fixture-ended", "w").close()

def test_waits(helper):
    atexit.register(open, "exit-handler-ran", "w")
    os.rename("pids", "started")
    helper.wait()
""",
    }
    result = run(tmp_path, files, "--maxfail=1")
    assert result.returncode == 1, result.stdout
    assert (tmp_path / "fixture-ended").exists() and (tmp_path / "exit-handler-ran").exists()
    pids = [int(pid) for pid in (tmp_path / "started").read_text().split()]
    wait_until(lambda: all(map(ended, pids)))


def test_ctrl_c_twice_ends_the_run_at_once_and_a_third_changes_nothing(tmp_path):
    files = {
        "conftest.py": """
import os, signal
from scripts import ci_fork_runner

signal.signal(signal.SIGINT, signal.default_int_handler)
ci_fork_runner.EXIT_SECONDS = 600
left_by = ci_fork_runner.ForkRunner.left_by


def interrupted(runner, children):
    os.kill(os.getpid(), signal.SIGINT)  # the third, while it cleans up
    return left_by(runner, children)


ci_fork_runner.ForkRunner.left_by = interrupted


def pytest_unconfigure():
    with open("ended", "w") as out:
        out.write(str(signal.getsignal(signal.SIGTERM) == signal.SIG_DFL))
""",
        # It passes the first on as the second, and goes on.
        "test_waits.py": """
import os, signal, time

def test_waits():
    signal.signal(signal.SIGINT, lambda *_: os.kill(os.getppid(), signal.SIGINT))
    with open("started", "w") as out:
        out.write(str(os.getpid()))
    os.kill(os.getppid(), signal.SIGINT)
    time.sleep(600)
""",
    }
    result = run(tmp_path, files)
    assert result.returncode == pytest.ExitCode.INTERRUPTED, result.stdout + result.stderr
    pid = int((tmp_path / "started").read_text())
    wait_until(lambda: ended(pid))
    assert (tmp_path / "ended").read_text() == "True"


def test_only_the_process_that_was_found_is_killed():
    """The number of one that is gone can belong to another by now."""
    talks = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "encoding": "utf-8"}
    with subprocess.Popen(["cat"], **talks) as child:
        RUNNER.kill({child.pid: "0"})
        child.stdin.write("alive\n")
        child.stdin.flush()
        assert child.stdout.readline() == "alive\n"
        RUNNER.kill(RUNNER.trees([child.pid]))
        assert child.wait(FALLBACK_TIMEOUT_SECS) == -signal.SIGKILL


def test_a_child_that_ended_is_not_ended_twice(monkeypatch):
    """Ctrl-C can come while the runner puts one away."""
    pid = os.posix_spawnp("true", ["true"], dict(os.environ))
    ours, theirs = socket.socketpair()
    theirs.close()
    child = SimpleNamespace(pid=pid, pidfd=os.pidfd_open(pid), sock=ours, slot=0)
    runner = SimpleNamespace(
        children={pid: child}, selector=selectors.DefaultSelector(), left_by=lambda _children: []
    )

    close = os.close

    def interrupted(descriptor):
        close(descriptor)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(os, "close", interrupted)
        RUNNER.ForkRunner.reap(runner, None, child)
    RUNNER.ForkRunner.stop_children(runner)
    assert runner.children == {}


def test_a_fixture_that_never_ends_does_not_outlive_the_run(tmp_path):
    files = {
        "conftest.py": "from scripts import ci_fork_runner\n\nci_fork_runner.EXIT_SECONDS = 1\n",
        "test_waits.py": """
import os, signal, time
import pytest

@pytest.fixture
def endless():
    yield
    open("reached", "w").close()
    time.sleep(600)

def test_waits(endless):
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGALRM])
    with open("started", "w") as out:
        out.write(str(os.getpid()))
    os.kill(os.getppid(), signal.SIGKILL)
    while os.getppid() == int(os.environ["PYTEST_XDIST_TESTRUNUID"].partition("-")[0]):
        time.sleep(0.01)
""",
    }
    result = run(tmp_path, files)
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    pid = int((tmp_path / "started").read_text())
    wait_until(lambda: ended(pid))
    assert (tmp_path / "reached").exists()


def test_a_run_that_is_told_to_end_leaves_no_process(tmp_path):
    """As the runner of a job does to one that is cancelled or over its time."""
    waits = """
import os, signal, subprocess, sys

def test_waits():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open("started", "w") as out:
        out.write(str(child.pid))
    os.kill(os.getppid(), signal.SIGTERM)
    child.wait()
"""
    result = run(tmp_path, {"test_waits.py": waits})
    assert result.returncode == 128 + signal.SIGTERM, result.stdout + result.stderr
    pid = int((tmp_path / "started").read_text())
    wait_until(lambda: ended(pid))


def test_a_file_that_keeps_killing_its_process_is_given_up_with_the_count(everything):
    assert "it was killed by SIGKILL" in everything.out
    assert "3 processes died; 2 tests did not run" in everything.out


def test_a_slow_file_is_cut_into_processes_that_share_its_tests(everything):
    rows = [line.split() for line in (everything.root / "parts").read_text().splitlines()]
    assert sorted(int(n) for n, _ in rows) == list(range(10))
    assert len({pid for _, pid in rows}) == 4


def test_an_error_outside_any_test_fails_the_file_once(everything):
    assert everything.out.count("RuntimeError: a plugin broke at the end") == 1, everything.out
    assert (everything.root / "plugin-breaks").read_text() == "ran "
    assert "INTERNALERROR" not in everything.out
    assert "1 deselected" in everything.out


def test_slices_that_collected_different_tests_fail_the_file(everything):
    assert "two processes collected different tests from this file (1 and 1)" in everything.out


def test_files_of_one_group_never_run_at_the_same_time(everything):
    lines = (everything.root / "intervals").read_text().splitlines()
    spans = sorted((float(a), float(b), name) for a, b, name in map(str.split, lines))
    assert len(spans) == 6
    assert Counter(name for *_, name in spans) == {"test_group_a": 3, "test_group_b": 3}
    for (_, end, _), (begin, _, _) in zip(spans, spans[1:]):
        assert end <= begin


def test_a_file_that_waits_for_its_group_waits_for_a_free_place_too():
    def child(waiting, group):
        sock = SimpleNamespace(send=lambda _data: None)
        return SimpleNamespace(waiting=waiting, groups={group}, deadline=None, sock=sock)

    children = [child(False, "a"), child(True, "a"), child(True, "b"), child(True, "c")]
    runner = SimpleNamespace(
        workers=2, children=dict(enumerate(children)), deadline=lambda _timeout: None
    )
    RUNNER.ForkRunner.grant_groups(runner)
    assert [one.waiting for one in children] == [False, True, False, True]
    del runner.children[0]
    RUNNER.ForkRunner.grant_groups(runner)
    assert [one.waiting for one in children[1:]] == [False, False, True]


def test_plugins_are_told_about_the_parent_and_each_child(everything):
    assert len((everything.root / "parent-ready").read_text().split()) == 1
    rows = [line.split() for line in (everything.root / "children").read_text().splitlines()]
    # One process per file, three more slices of each of two files, and one after each death that
    # left tests to run: test_exits, test_hangs and two of test_killed_each_time's three.
    assert len({pid for pid, *_ in rows}) == len(rows) == len(FILES) - 1 + 2 * 3 + 4
    assert {worker for _, worker, _ in rows} <= {f"gw{n}" for n in range(8)}
    assert all(run.startswith(f"{worker}-") for _, worker, run in rows)


def test_each_worker_s_timing_file_begins_as_an_xdist_worker_s_does(everything):
    """So one that ends in the import of a file says on which machine, and since when."""
    files = [
        [json.loads(line)["event"] for line in path.read_text().splitlines()]
        for path in (everything.root / "progress").iterdir()
    ]
    for events in files:
        assert events[:2] == ["machine", "collection_start"] and events.count("machine") == 1
    children = (everything.root / "children").read_text().splitlines()
    assert sum(events.count("collection_start") for events in files) == len(children)


def test_the_run_stops_at_maxfail(tmp_path):
    failing = "def test_a():\n    assert False\n\n\ndef test_b():\n    assert False\n"
    result = run(tmp_path, {f"test_{n}.py": failing for n in range(30)}, "--maxfail=2")
    assert result.returncode == 1, result.stdout
    assert "stopping after" in result.stdout
    assert len(outcomes(tmp_path)) < 60


def test_an_empty_run_is_no_success(tmp_path):
    result = run(tmp_path, {"helper.py": ""})
    assert result.returncode == pytest.ExitCode.NO_TESTS_COLLECTED, result.stdout


def test_coverage_holds_what_the_parent_and_every_child_ran(tmp_path):
    import coverage

    files = {
        ".coveragerc": "[run]\nparallel = true\n",
        "conftest.py": "import mod\n",
        "mod.py": "def one():\n    return 1\n\n\ndef two():\n    return 2\n\n\ndef three():\n    return 3\n",
        "never.py": "x = 1\n",
        "test_one.py": "import mod\n\n\ndef test_one():\n    assert mod.one() == 1\n",
        "test_two.py": "import mod\n\n\ndef test_two():\n    assert mod.two() == 2\n",
    }
    result = run(tmp_path, files, "-p", "pytest_cov", "--cov=.", "--cov-report=")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [path.name for path in tmp_path.glob(".coverage*") if path.name != ".coveragerc"] == [
        ".coverage"
    ]
    data = coverage.CoverageData(str(tmp_path / ".coverage"))
    data.read()
    lines = {Path(name).name: set(data.lines(name) or ()) for name in data.measured_files()}
    assert lines["mod.py"] == {1, 2, 5, 6, 9}
    assert lines["test_one.py"] and lines["test_two.py"]
    assert lines["never.py"] == set()


def test_the_shard_retry_runs_only_the_failed_test_again(tmp_path):
    flaky = (
        "from pathlib import Path\n\n\n"
        "def test_flaky():\n"
        "    seen = Path('seen')\n"
        "    if not seen.exists():\n"
        "        seen.write_text('x')\n"
        "        raise AssertionError('first try only')\n"
    )
    counted = (
        "def count(name):\n    with open('runs', 'a') as out:\n        out.write(name + ' ')\n\n\n"
        "count('import')\n\n\ndef test_fine():\n    count('test')\n"
    )
    result = run(
        tmp_path,
        {
            "test_flaky.py": flaky,
            "test_fine.py": counted,
            "changed": "# files this pull request changed\n",
        },
        *("-p", "scripts.ci_shard_retry"),
        CI_SHARD_RETRY="1",
        CI_SHARD_RETRY_EVENT="pull_request",
        CI_SHARD_RETRY_RECORD=str(tmp_path / "record.jsonl"),
        CI_SHARD_RETRY_CHANGED_FILES=str(tmp_path / "changed"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_flaky" in (tmp_path / "record.jsonl").read_text()
    assert (tmp_path / "runs").read_text() == "import test "


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["-n", "2"], "pass -n0 with it"),
        (["test_a.py::test_a"], "takes files and directories, not node ids"),
        (["--fork-workers=-1"], "needs a positive number"),
    ],
)
def test_arguments_it_cannot_honour_stop_the_run(tmp_path, args, message):
    result = run(tmp_path, {"test_a.py": "def test_a():\n    pass\n"}, *args)
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert message in result.stdout + result.stderr


def test_a_host_that_refuses_process_descriptors_is_not_supported(monkeypatch):
    def refuse(_pid):
        raise OSError(errno.ENOSYS, "a sandbox does not know the call")

    monkeypatch.setattr(os, "pidfd_open", refuse)
    assert not RUNNER.supported()
    monkeypatch.delattr(os, "pidfd_open")
    assert not RUNNER.supported()


class Item:
    def __init__(self, name, mark):
        self.name, self.mark = name, mark

    def get_closest_marker(self, name):
        return self.mark


def test_slices_cover_every_item_once_and_keep_a_group_together():
    def item(name, group=None):
        mark = None if group is None else SimpleNamespace(args=(group,), kwargs={})
        return Item(name, mark)

    items = [item(f"t{n}", "g" if n % 5 == 0 else None) for n in range(23)]
    for slices in (1, 2, 4, 30):
        parts = [RUNNER.slice_items(items, index, slices) for index in range(slices)]
        assert sorted(i.name for part in parts for i in part) == sorted(i.name for i in items)
        assert {i.name for i in items if i.mark} <= {i.name for i in parts[0]}


def test_the_progress_line_names_a_test_without_its_parameters():
    child = RUNNER.Child(1, 2, None, RUNNER.Unit("test_a.py", None, 1.0, 1, 3), 0, 0.0, None)
    assert child.place() == "test_a.py [2/3]"
    child.running, child.location = "test_a.py::test_a[::error::x]", ("test_a.py", 6, "test_a[...]")
    assert child.place() == "test_a.py:7"
    child.location = ("test_a.py", None, "test_a[...]")
    assert child.place() == "test_a.py"


def test_a_value_marshal_cannot_hold_is_sent_as_text():
    sent = RUNNER._plain({"path": Path("/x"), "rows": [(1, {2})], "ok": None})
    assert sent == {"path": repr(Path("/x")), "rows": [(1, [2])], "ok": None}
