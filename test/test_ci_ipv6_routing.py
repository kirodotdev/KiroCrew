"""Native IPv6 routing preserves nodes, coverage and fail-closed verdicts."""

from __future__ import annotations

import configparser
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from ci_shards_helpers import full_run_shards
from coverage import CoverageData

from conftest import _find_posix_test_shell
from scripts.ci import coverage_core
from scripts.ci_file_shards import file_shard, read_pins

ROOT = Path(__file__).resolve().parents[1]
TARGETS = (
    "test/test_platform_compat.py",
    "test/test_platform_compat_listening_ports.py",
    "test/test_connections_oauth_relay.py",
)
PEER = TARGETS[0] + "::test_native_tcp_peer_identifies_client_process_not_server"
WINDOWS_NAME = "test_windows_finds_real_ipv6_loopback_listener"
EXPECTED = {
    PEER + f"[{int(socket.AF_INET6)}-::1]",
    TARGETS[1] + "::TestFindListeningPidsErrors::" + WINDOWS_NAME,
    TARGETS[2] + "::test_a_localhost_paste_reaches_a_listener_bound_to_ipv6_loopback_only",
}


@pytest.fixture(scope="module")
def jobs():
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]


def _step(jobs, job, prefix):
    return next(s for s in jobs[job]["steps"] if s.get("name", "").startswith(prefix))


def _marker_expressions(jobs, job):
    """The ``-m`` expression of each pytest command in a backend job, in order.

    The last one is the full-suite run; the others are the leaf and reduced scopes.
    """
    body = _step(jobs, job, "Run tests")["run"].replace("\\\n", " ")
    commands = re.findall(r"^\s*(?:python -m )?pytest .+$", body, re.MULTILINE)
    expressions = []
    for command in commands:
        m = re.search(r'-m\s+"([^"]+)"', command)
        assert m is not None, f"no -m expression found in: {command}"
        expressions.append(m.group(1))
    return expressions


def _run(argv, cwd, env=None, **kwargs):
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        **kwargs,
    )


def _collect_argv(basetemp, *args):
    """A nested ``--collect-only`` of only the TARGETS.

    Pytest otherwise offers every sibling in ``test/`` to ``pytest_collect_file``.
    ``--ignore-glob=*`` refuses every path that is not a named argument (pytest never
    ignores an initial path), so the child reads only the TARGETS.
    """
    return [
        sys.executable,
        "-m",
        "pytest",
        "-n0",
        "--no-cov",
        "--collect-only",
        "-qq",
        "--color=no",
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(basetemp),
        "--ignore-glob=*",
        *args,
        *TARGETS,
    ]


def _env(root):
    env = dict(os.environ)
    for key in (
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "COV_CORE_SOURCE",
        "COV_CORE_DATAFILE",
        "COV_CORE_CONFIG",
        "COVERAGE_PROCESS_START",
        "KIROCREW_HOME",
        # A nested measured run chooses its own core and branch setting. A lane
        # that switches to sysmon and lines only would otherwise hand both to
        # the child, whose branch arcs these tests compare.
        *coverage_core.SWITCH_ENV,
    ):
        env.pop(key, None)
    env.update(
        PYTHONPATH=os.pathsep.join((str(ROOT / "src"), str(ROOT))),
        PYTHONDONTWRITEBYTECODE="1",
        COVERAGE_FILE=str(root / ".coverage"),
        TMPDIR=str(root),
        TMP=str(root),
        TEMP=str(root),
    )
    return env


def _combine_body(jobs, root):
    """The Coverage Combine step's body, for a ``root`` staged like the job's checkout.

    The step runs its report script by repository path with ``python3``; the
    script is copied to that path under ``root`` and ``python3`` is bound to
    this interpreter, which a Windows environment does not put on PATH by that name.
    """
    body = _step(jobs, "coverage-combine", "Combine into")["run"]
    for name in set(re.findall(r"(?<![\w./-])(scripts/[\w./-]+\.py)", body)):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    return f'python3() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n' + body


def _shell(body, cwd, env):
    shell = _find_posix_test_shell() if os.name == "nt" else shutil.which("bash")
    assert shell, "CI routing tests require native Git Bash on Windows or Bash on POSIX"
    return _run([shell, "-eo", "pipefail", "-c", body], cwd, env)


@pytest.mark.parametrize("platform", ["posix", "nt"])
@pytest.mark.parametrize("available", [True, False])
def test_shell_requires_bash_with_native_windows_resolver(monkeypatch, platform, available):
    module = sys.modules[__name__]
    bash = "/usr/bin/bash" if platform == "posix" else "C:/Program Files/Git/bin/bash.exe"
    expected = bash if available else None
    calls = []

    def which(name):
        assert platform == "posix", "Windows must not select a PATH/WSL Bash"
        assert name == "bash", "sh may be dash and reject pipefail"
        return expected

    def native_shell():
        # The shared POSIX resolver legitimately returns sh, not necessarily Bash.
        return "/usr/bin/sh" if platform == "posix" else expected

    monkeypatch.setattr(module, "os", SimpleNamespace(name=platform))
    monkeypatch.setattr(module, "shutil", SimpleNamespace(which=which))
    monkeypatch.setattr(module, "_find_posix_test_shell", native_shell)
    monkeypatch.setattr(module, "_run", lambda *args: calls.append(args))
    if available:
        _shell("false | true", ROOT, {})
        assert calls == [([bash, "-eo", "pipefail", "-c", "false | true"], ROOT, {})]
    else:
        with pytest.raises(AssertionError, match="Bash"):
            _shell("false | true", ROOT, {})
        assert not calls


_FILE_COUNTER_PLUGIN = """
import os

def pytest_collect_file(file_path, parent):
    with open(os.environ["COLLECT_FILE_LOG"], "a", encoding="utf-8") as fh:
        fh.write(str(file_path) + "\\n")
"""


def test_a_nested_collection_reads_only_the_named_files(tmp_path):
    """The nested collect offers pytest only the TARGETS, not every sibling in test/."""
    (tmp_path / "plugin").mkdir()
    (tmp_path / "plugin" / "count_collect_files.py").write_text(_FILE_COUNTER_PLUGIN, "utf-8")
    log = tmp_path / "collected-files.txt"
    env = _env(tmp_path)
    env["PYTHONPATH"] = os.pathsep.join((str(tmp_path / "plugin"), env["PYTHONPATH"]))
    env["COLLECT_FILE_LOG"] = str(log)
    argv = _collect_argv(tmp_path / "bt", "-p", "count_collect_files")
    result = _run(argv, ROOT, env)
    assert result.returncode == 0, result.stdout + result.stderr
    offered = {Path(line).resolve() for line in log.read_text("utf-8").splitlines()}
    assert offered == {(ROOT / target).resolve() for target in TARGETS}


# One nested ``--collect-only`` of the TARGETS takes about 2 s on an idle host and
# 8 to 13 s on a host running the full suite at 8 workers. The test needs up to eight of
# them. Run sequentially, that puts up to 480 s of inner budget inside the 120 s
# ``--timeout`` every test gets, so pytest-timeout fires on the sum. They are independent (each
# is its own interpreter), so they run CONCURRENTLY -- wall time is the slowest one, not
# the sum -- and each keeps ``_run``'s 60 s cap: that cap is the ratchet on how slow a
# single collection may get, and concurrency is what fixes the budget, not a looser cap.
# Each child also reads only the TARGETS (``_collect_argv``), not the ~4,600 siblings
# pytest otherwise walks, which took about 40% of a child's time.


def test_each_os_collects_every_node_exactly_once(jobs, tmp_path):
    """Linux splits the native IPv6 nodes off to their own job; Windows' shards keep them."""

    def collect(*args):
        # ``--basetemp`` under THIS test's tmp_path (testing-conventions: a nested pytest
        # always gets one), so its startup prune and its output describe only its run.
        basetemp = tmp_path / "bt" / str(abs(hash(args)))
        result = _run(_collect_argv(basetemp, *args), ROOT, _env(tmp_path))
        assert result.returncode == 0, result.stdout + result.stderr
        nodes = [line for line in result.stdout.splitlines() if line.startswith("test/")]
        assert nodes and len(nodes) == len(set(nodes))
        return set(nodes)

    def shards(job, pin_file):
        # Only the owners of these files can collect their items.
        pins = ROOT / "scripts" / pin_file
        placed = read_pins(pins, 8)
        owners = sorted({file_shard(ROOT / target, ROOT, 8, placed) for target in TARGETS})
        # Linux adds a clause in shell for tests that none of these files holds.
        marker = _marker_expressions(jobs, job)[-1].partition("${")[0]
        return [
            (
                "-p",
                "scripts.ci_file_shards",
                "--file-shards=8",
                f"--file-shard={owner}",
                f"--file-shard-pins={pins}",
                "-m",
                marker,
            )
            for owner in owners
        ]

    linux = shards("backend-test", "ci_file_shard_pins.txt")
    windows = shards("backend-test-windows", "ci_file_shard_pins_windows.txt")
    runs = [(), ("-m", "ipv6_required"), *linux, *windows]
    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        original, ipv6, *collected = pool.map(lambda a: collect(*a), runs)
    assert ipv6 == EXPECTED
    assert PEER + f"[{int(socket.AF_INET)}-127.0.0.1]" in original
    for expected, nodes in (
        (original - ipv6, collected[: len(linux)]),
        (original, collected[len(linux) :]),
    ):
        assert set().union(*nodes) == expected
        assert sum(map(len, nodes)) == len(expected), "a node is on two shards"


def test_workflow_routes_every_scope_without_changing_local_defaults(jobs):
    config = configparser.ConfigParser()
    config.read(ROOT / "setup.cfg", encoding="utf-8")
    markers = config["tool:pytest"]["markers"]
    assert "ipv6_required:" in markers
    assert "real_venv:" in markers
    assert "ipv6_required" not in config["tool:pytest"]["addopts"]
    assert "real_venv" not in config["tool:pytest"]["addopts"]
    assert config["tool:pytest"]["testpaths"] == (
        "test src/kiro_crew/apps/builtins src/kiro_crew/crew_image"
    )
    # Every backend shard deselects the real_venv tests, which run only in the
    # wheel-engine-real-venv job. The Linux shards also leave the ipv6_required tests
    # to backend-test-ipv6; the Windows shards run them, so no scope may drop them.
    for name, ipv6_excluded in (("backend-test", True), ("backend-test-windows", False)):
        expressions = _marker_expressions(jobs, name)
        assert expressions, f"{name} runs no pytest command"
        for expr in expressions:
            assert ("ipv6_required" in expr) == ipv6_excluded, f"{name}: {expr}"
            assert not ipv6_excluded or "not ipv6_required" in expr, f"{name}: {expr}"
            assert "not real_venv" in expr, f"{name}: {expr}"
        assert full_run_shards(jobs[name]) == list(range(1, 9))
    hosted = jobs["backend-test-ipv6"]
    assert hosted["needs"] == ["changes", "await-fast-gate", "lint-gate"]
    # Off the fleet, whose Linux containers are not relied on for `::1`. A fork cannot
    # reach the organization's runner group, so it keeps the hosted image.
    assert hosted["runs-on"] == (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
        "|| 'ubuntu-latest' }}"
    )
    assert "strategy" not in hosted
    # The rendered check name: the failure tools and past runs know the job by it.
    assert hosted["name"] == "Backend Tests (IPv6, ubuntu-latest)"
    # Not diff-gated: its only condition is the lint gate's own success.
    assert hosted["if"] == "${{ !cancelled() && needs.lint-gate.result == 'success' }}"
    assert "continue-on-error" not in hosted
    assert hosted["defaults"]["run"]["shell"] == "bash"
    run = _step(jobs, "backend-test-ipv6", "Run required")["run"]
    assert "-m ipv6_required" in run and "--file-shard" not in run
    assert all(target in run for target in TARGETS)
    assert 'if [ "$LEAF_TESTS" = "true" ]; then REPEAT=3; fi' in run
    assert "COVERAGE=(--no-cov)" in run
    for flag in ("ONLY_FRONTEND", "LEAF_TESTS"):
        assert f'[ "${flag}" != "true" ]' in run
    ordinary = _step(jobs, "backend-test", "Run tests")["run"]
    assert re.findall(r"--cov=\S+", run.replace(")", "")) == re.findall(r"--cov=\S+", ordinary)
    for step in hosted["steps"]:
        assert not step.get("continue-on-error")
    upload = _step(jobs, "backend-test-ipv6", "Upload IPv6")
    assert upload["with"] == {
        "name": "coverage-ipv6",
        "path": ".coverage.ipv6",
        "include-hidden-files": True,
        "if-no-files-found": "error",
    }
    assert "only_frontend != 'true'" in upload["if"]
    assert "leaf_tests != 'true'" in upload["if"]
    combine = jobs["coverage-combine"]
    assert "backend-test-ipv6" in combine["needs"]
    download = _step(jobs, "coverage-combine", "Download required IPv6")
    assert download["with"] == {"name": "coverage-ipv6"}
    gate = jobs["coverage-gate"]
    assert (
        "backend-test-ipv6" in gate["needs"]
        and gate["if"]
        == "${{ !cancelled() && (github.event_name != 'push' || vars.MERGE_QUEUE_ENABLED != 'true' || github.actor != 'github-merge-queue[bot]') }}"
    )
    guard = _step(jobs, "coverage-gate", "Require upstream")
    assert guard["env"]["IPV6"] == "${{ needs.backend-test-ipv6.result }}"


@pytest.mark.parametrize("mode", ["full", "frontend", "leaf"])
@pytest.mark.parametrize("status", ["success", "failure", "cancelled", "skipped", ""])
def test_gate_executes_fail_closed_for_ipv6_in_every_scope(jobs, tmp_path, mode, status):
    env = dict(
        _env(tmp_path),
        IPV6=status,
        # kernel-lock-owner is skipped on a frontend-only diff; use the correct
        # per-mode value so the gate is satisfied on the kernel-lock-owner check
        # before it reaches the IPV6 check.
        KERNEL_LOCK_OWNER="skipped" if mode == "frontend" else "success",
        BE="success",
        FE="success",
        FCM="success",
        CC="success" if mode == "full" else "skipped",
        ONLY_BACKEND="false",
        ONLY_FRONTEND=str(mode == "frontend").lower(),
        LEAF_TESTS=str(mode == "leaf").lower(),
    )
    result = _shell(_step(jobs, "coverage-gate", "Require upstream")["run"], tmp_path, env)
    assert (result.returncode == 0) == (status == "success"), result.stdout + result.stderr
    if status != "success":
        assert "backend-test-ipv6=" in result.stdout


@pytest.mark.parametrize("fault", [None, "empty", "missing", "skip", "failure"])
def test_ipv6_report_requires_nonempty_complete_native_execution(jobs, tmp_path, fault):
    names = [node.split("::")[-1] for node in sorted(EXPECTED)]
    if fault == "empty":
        names = []
    elif fault == "missing":
        names = names[1:]
    cases = []
    for index, name in enumerate(names):
        status = "<skipped/>" if name == WINDOWS_NAME else ""
        if index == 0 and fault in {"skip", "failure"}:
            status += "<skipped/>" if fault == "skip" else "<failure/>"
        cases.append(f'<testcase name="{escape(name, quote=True)}">{status}</testcase>')
    (tmp_path / "ipv6.xml").write_text(
        "<testsuite>" + "".join(cases) + "</testsuite>", encoding="utf-8"
    )
    body = _step(jobs, "backend-test-ipv6", "Run required")["run"]
    check = body.split("python - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    result = _run(
        [sys.executable, "-"],
        tmp_path,
        dict(_env(tmp_path), RUNNER_TEMP=str(tmp_path)),
        input=check,
    )
    assert (result.returncode == 0) == (fault is None), result.stdout + result.stderr


@pytest.fixture
def coverage_root():
    # The real omit policy excludes pytest-of-* trees, not source checkouts.
    with tempfile.TemporaryDirectory(prefix="ipv6-coverage-") as directory:
        yield Path(directory)


def test_real_coverage_combine_preserves_both_routes_and_requires_ipv6(jobs, coverage_root):
    tmp_path = coverage_root

    def write(name, content):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    sources = [
        "src/kiro_crew",
        "src/kiro_crew/crew_packaging",
    ]
    for source in sources:
        directory = Path(source)
        while directory != Path("src"):
            write(str(directory / "__init__.py"), "")
            directory = directory.parent
        write(
            source + "/probe.py",
            "def choose(value):\n    if value:\n        return 1\n    return 0\n",
        )
    write("setup.cfg", (ROOT / "setup.cfg").read_text(encoding="utf-8"))
    write("pytest.ini", "[pytest]\nmarkers =\n    ipv6_required: native IPv6\n")
    write(
        "test_probe.py",
        "import pytest\nfrom kiro_crew import probe as core\n"
        "from kiro_crew.crew_packaging import probe as packaging\n"
        "@pytest.mark.parametrize('value', [0, pytest.param(1, marks=pytest.mark.ipv6_required)])\n"
        "def test_branch(value):\n"
        "    for module in (core, packaging):\n"
        "        assert module.choose(value) == value\n",
    )
    env = _env(tmp_path)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONPATH"] = str(tmp_path / "src")
    staged = tmp_path / "staged"
    staged.mkdir()
    for route, marker in (
        ("baseline", ""),
        ("fleet", "not ipv6_required"),
        ("ipv6", "ipv6_required"),
    ):
        body = _step(
            jobs,
            "backend-test-ipv6" if route == "ipv6" else "backend-test",
            "Run required" if route == "ipv6" else "Run tests",
        )["run"]
        selectors = re.findall(r"--cov=\S+", body.replace(")", ""))
        result = _run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "pytest_cov.plugin",
                "-q",
                "--cov-report=",
                *selectors,
                "-m",
                marker,
            ],
            tmp_path,
            env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        (tmp_path / ".coverage").rename(staged / route)
    baseline = CoverageData(basename=str(staged / "baseline"))
    baseline.read()
    assert baseline.has_arcs(), "without arcs the comparison below compares nothing"
    shutil.copyfile(staged / "fleet", tmp_path / ".coverage.1")
    body = _combine_body(jobs, tmp_path)
    result = _shell(body, tmp_path, env)
    assert result.returncode != 0 and "required IPv6 coverage data missing" in result.stdout
    assert not (tmp_path / "coverage.xml").exists()
    shutil.copyfile(staged / "ipv6", tmp_path / ".coverage.ipv6")
    # Supply the independent required lane without filling any IPv6-only arcs.
    shutil.copyfile(staged / "fleet", tmp_path / ".coverage.kernel-lock-owner")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
    result = _shell(body, tmp_path, env)
    assert result.returncode == 0, result.stdout + result.stderr
    combined = CoverageData(basename=str(tmp_path / ".coverage"))
    combined.read()
    assert combined.measured_files() == baseline.measured_files()
    for name in baseline.measured_files():
        assert sorted(combined.arcs(name)) == sorted(baseline.arcs(name)), name
    recorded = {}
    for key in combined.measured_files():
        normalized = key.replace("\\", "/")
        assert normalized not in recorded, "duplicate source identity"
        recorded[normalized] = key
    for source in sources:
        name = source + "/probe.py"
        assert name in recorded
        assert sorted(combined.lines(recorded[name])) == [1, 2, 3, 4]
    assert (tmp_path / "coverage.xml").is_file()
